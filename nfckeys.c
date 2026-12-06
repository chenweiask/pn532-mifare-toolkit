/* nfckeys - 用已知密钥读 / 写 / 抹 MIFARE Classic，不做任何破解。
 *
 * 用法:
 *   nfckeys read   <out.mfd>   <keyspec.txt>
 *   nfckeys write  <dump.mfd>  <keyspec.txt>
 *   nfckeys format <keyspec.txt>
 *
 * keyspec 支持两种行格式，可混用，同一扇区可写多行（= 多个候选密钥）:
 *   <扇区号> <A|B> <12位hex>        追加一个候选密钥
 *   <扇区号> <keyA|-> <keyB|->      旧格式：一次给 A 和 B 各一个
 * '#' 开头是注释。
 *
 * read 输出:
 *   SECTOR <n> A|B <keyhex>   认证成功，用的是哪把
 *   SECTOR <n> FAIL / SKIP
 *   BLOCKFAIL <block>         认证过了但这个块读不出来
 *   DONE <读到的块数>/<总块数>
 *
 * write 输出:
 *   WRT <n> OK <A|B> <keyhex> 用这把密钥写成功
 *   WRT <n> NOAUTH            候选密钥全都认证不过
 *   WRT <n> WRITEF            认证过了但写不进去（ACL 不允许 / 写保护）
 *   WRT <n> SKIP
 *   BLOCKFAIL <block>
 *   UID <0|1>                 block 0（UID）有没有写进去
 *   DONE <写成功的扇区数>/<总扇区数>
 *
 * format 输出:
 *   FMT <n> OK <A|B> <keyhex> / NOAUTH / WRITEF / SKIP
 *   BLOCKFAIL <block>
 *   DONE <抹成功的扇区数>/<总扇区数>
 *
 * 为什么不用 mfoc / nfc-mfclassic：
 *   - mfoc 没有「只读不破解」模式；
 *   - nfc-mfclassic 读模式认证失败直接 return false 中止整轮；
 *   - nfc-mfclassic 的写/抹循环从 uiBlock=4 起步，扇区 0 根本不在遍历范围内；
 *   - nfc-mfclassic 无论成败都 exit(0)，只能靠解析输出判断，而它的认证失败行
 *     （Error: authentication failed）很容易被漏掉，于是没写进去也报成功。
 * 认证/读写一律走 libnfc + NP_EASY_FRAMING，由 PN532 固件完成 Crypto1。
 */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <stdint.h>
#include <nfc/nfc.h>

#define MAX_SECTORS 40
#define MAX_CAND    64
#define BLOCK_BYTES 16

static const nfc_modulation NM_MIFARE = { .nmt = NMT_ISO14443A, .nbr = NBR_106 };

/* 抹成空白：尾块 = KeyA/KeyB 都回出厂值，ACL 回默认 */
static const uint8_t BLANK_TRAILER[16] = {
    0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF,  0xFF, 0x07, 0x80, 0x69,
    0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF
};
static const uint8_t ZERO16[16] = { 0 };

typedef struct {
    uint8_t key[6];
    int keyb;                     /* 0 = KeyA, 1 = KeyB */
} cand_t;

static cand_t CANDS[MAX_SECTORS][MAX_CAND];
static int NCAND[MAX_SECTORS];
/* 每个扇区第一把 A / 第一把 B：read 模式回填尾块用 */
static uint8_t FIRST_A[MAX_SECTORS][6], FIRST_B[MAX_SECTORS][6];
static int HAS_A[MAX_SECTORS], HAS_B[MAX_SECTORS];

static int hex2bin(const char *s, uint8_t *out, int n) {
    if ((int)strlen(s) != n * 2) return -1;
    for (int i = 0; i < n; i++) {
        unsigned v;
        if (sscanf(s + i * 2, "%2x", &v) != 1) return -1;
        out[i] = (uint8_t)v;
    }
    return 0;
}

static void add_cand(int s, const uint8_t *key, int keyb) {
    if (s < 0 || s >= MAX_SECTORS) return;
    for (int i = 0; i < NCAND[s]; i++)
        if (CANDS[s][i].keyb == keyb && memcmp(CANDS[s][i].key, key, 6) == 0)
            return;                                   /* 去重 */
    if (NCAND[s] >= MAX_CAND) return;
    memcpy(CANDS[s][NCAND[s]].key, key, 6);
    CANDS[s][NCAND[s]].keyb = keyb;
    NCAND[s]++;
    if (keyb) {
        if (!HAS_B[s]) { memcpy(FIRST_B[s], key, 6); HAS_B[s] = 1; }
    } else {
        if (!HAS_A[s]) { memcpy(FIRST_A[s], key, 6); HAS_A[s] = 1; }
    }
}

/* 扇区布局：1K/Mini 每扇区 4 块；4K 前 32 扇区 4 块，后 8 扇区 16 块 */
static void sector_range(int sak, int s, int *first, int *count) {
    if (sak == 0x18 && s >= 32) { *first = 128 + (s - 32) * 16; *count = 16; }
    else { *first = s * 4; *count = 4; }
}

static int sector_count(int sak) {
    if (sak == 0x18) return 40;
    if (sak == 0x09) return 5;
    return 16;
}

static int card_blocks(int sak) {
    if (sak == 0x18) return 256;
    if (sak == 0x09) return 20;
    return 64;
}

/* MIFARE Classic 命令：打开 NP_EASY_FRAMING 后认证/读写都由模块自己完成。
 * 返回收到的字节数，出错返回负值。写成功时返回 0（卡只回 ACK，没有数据）。 */
static int mifare_cmd(nfc_device *pnd, uint8_t cmd, uint8_t block,
                      const uint8_t *param, size_t paramlen,
                      uint8_t *rx, size_t rxmax)
{
    uint8_t tx[32];
    if (paramlen + 2 > sizeof(tx)) return -1;
    tx[0] = cmd;
    tx[1] = block;
    if (paramlen) memcpy(tx + 2, param, paramlen);
    if (nfc_device_set_property_bool(pnd, NP_EASY_FRAMING, true) < 0) return -1;
    return nfc_initiator_transceive_bytes(pnd, tx, 2 + paramlen, rx, rxmax, -1);
}

static int auth_block(nfc_device *pnd, uint8_t block, const uint8_t *key,
                      const uint8_t *uid4, int keyb)
{
    uint8_t param[10], rx[32];
    memcpy(param, key, 6);
    memcpy(param + 6, uid4, 4);
    return mifare_cmd(pnd, keyb ? 0x61 : 0x60, block, param, sizeof(param),
                      rx, sizeof(rx));
}

/* 认证失败/读写失败后卡片状态就乱了，下一次操作前必须重新做防冲突选卡。
 * 顺带刷新 uid4：写 block 0 改掉 UID 之后，后续认证必须用新 UID。 */
static int reselect(nfc_device *pnd, nfc_target *nt, uint8_t *uid4) {
    if (nfc_initiator_select_passive_target(pnd, NM_MIFARE, NULL, 0, nt) <= 0)
        return -1;
    if (nt->nti.nai.szUidLen >= 4)
        memcpy(uid4, nt->nti.nai.abtUid + nt->nti.nai.szUidLen - 4, 4);
    return 0;
}

static int load_keyspec(const char *path) {
    FILE *fp = fopen(path, "r");
    if (!fp) { printf("ERR cannot open keyspec: %s\n", path); return -1; }
    char line[256];
    while (fgets(line, sizeof line, fp)) {
        int s;
        char t1[64], t2[64];
        uint8_t k[6];
        if (line[0] == '#' || line[0] == '\n' || line[0] == '\r') continue;
        if (sscanf(line, "%d %63s %63s", &s, t1, t2) != 3) continue;
        if (s < 0 || s >= MAX_SECTORS) continue;
        if ((!strcmp(t1, "A") || !strcmp(t1, "a")) && hex2bin(t2, k, 6) == 0) {
            add_cand(s, k, 0);
        } else if ((!strcmp(t1, "B") || !strcmp(t1, "b")) && hex2bin(t2, k, 6) == 0) {
            add_cand(s, k, 1);
        } else {                                   /* 旧格式：<扇区> <keyA|-> <keyB|-> */
            if (strcmp(t1, "-") && hex2bin(t1, k, 6) == 0) add_cand(s, k, 0);
            if (strcmp(t2, "-") && hex2bin(t2, k, 6) == 0) add_cand(s, k, 1);
        }
    }
    fclose(fp);
    return 0;
}

/* 往一个扇区写一块；失败就重选卡 + 重新认证再试一次。
 * 返回 0 成功，-1 写不进去（failblock 记下是哪块）。 */
static int write_block_retry(nfc_device *pnd, nfc_target *nt, uint8_t *uid4,
                             int first, const uint8_t *key, int keyb,
                             int b, const uint8_t *data, int *failblock)
{
    uint8_t rx[32];
    if (mifare_cmd(pnd, 0xA0, (uint8_t)b, data, 16, rx, sizeof rx) >= 0)
        return 0;
    if (reselect(pnd, nt, uid4) < 0) { *failblock = b; return -1; }
    if (auth_block(pnd, (uint8_t)first, key, uid4, keyb) < 0) { *failblock = b; return -1; }
    if (mifare_cmd(pnd, 0xA0, (uint8_t)b, data, 16, rx, sizeof rx) < 0) {
        *failblock = b;
        return -1;
    }
    return 0;
}

/* 用一把密钥把一个扇区抹成空白：数据块写全 0，尾块写出厂密钥 + 默认 ACL。
 * 尾块必须最后写——写完尾块这个扇区的密钥就变了。block 0 一律跳过。
 * 返回 0 成功；-1 重选卡失败；-2 这把密钥认证不过；-3 认证过了但写不进去。 */
static int try_format_sector(nfc_device *pnd, nfc_target *nt, int first, int count,
                             const uint8_t *key, int keyb, uint8_t *uid4,
                             int *failblock)
{
    if (reselect(pnd, nt, uid4) < 0) return -1;
    if (auth_block(pnd, (uint8_t)first, key, uid4, keyb) < 0) return -2;
    for (int i = 0; i < count; i++) {
        int b = first + i;
        if (b == 0) continue;
        const uint8_t *data = (i == count - 1) ? BLANK_TRAILER : ZERO16;
        if (write_block_retry(pnd, nt, uid4, first, key, keyb, b, data, failblock) < 0)
            return -3;
    }
    return 0;
}

/* 用一把密钥把一个扇区写成 dump 里的内容。尾块最后写。
 * block 0 含 UID：先验 BCC（错的写进去会废掉魔术卡），写不进去也不算致命——
 * 普通卡 block 0 只读，UID 写不进去不影响数据块。uidfail 记下结果。
 * 返回值含义同 try_format_sector。 */
static int try_write_sector(nfc_device *pnd, nfc_target *nt, int first, int count,
                            const uint8_t *key, int keyb, uint8_t *uid4,
                            const uint8_t *dump, int *failblock, int *uidfail)
{
    if (reselect(pnd, nt, uid4) < 0) return -1;
    if (auth_block(pnd, (uint8_t)first, key, uid4, keyb) < 0) return -2;
    for (int i = 0; i < count; i++) {
        int b = first + i;
        const uint8_t *data = dump + (size_t)b * BLOCK_BYTES;
        if (b == 0) {
            if ((data[0] ^ data[1] ^ data[2] ^ data[3] ^ data[4]) != 0) {
                *uidfail = 1;                       /* BCC 不对，不写 */
                continue;
            }
            uint8_t rx[32];
            if (mifare_cmd(pnd, 0xA0, 0, data, 16, rx, sizeof rx) < 0)
                *uidfail = 1;                       /* 普通卡只读，不致命 */
            continue;
        }
        if (write_block_retry(pnd, nt, uid4, first, key, keyb, b, data, failblock) < 0)
            return -3;
    }
    return 0;
}

static void print_key(char type, const uint8_t *k) {
    printf("%c %02X%02X%02X%02X%02X%02X", type, k[0], k[1], k[2], k[3], k[4], k[5]);
}

int main(int argc, char **argv)
{
    enum { M_READ, M_WRITE, M_FORMAT } mode = M_READ;
    const char *outpath = NULL, *dumppath = NULL, *specpath = NULL;

    if (argc >= 4 && !strcmp(argv[1], "read")) {
        outpath = argv[2]; specpath = argv[3];
    } else if (argc >= 4 && !strcmp(argv[1], "write")) {
        dumppath = argv[2]; specpath = argv[3]; mode = M_WRITE;
    } else if (argc >= 3 && !strcmp(argv[1], "format")) {
        specpath = argv[2]; mode = M_FORMAT;
    } else {
        fprintf(stderr, "usage: nfckeys read   <out.mfd>  <keyspec.txt>\n"
                        "       nfckeys write  <dump.mfd> <keyspec.txt>\n"
                        "       nfckeys format <keyspec.txt>\n");
        return 2;
    }
    setvbuf(stdout, NULL, _IOLBF, 0);   /* 后端按行读进度，不能攒在缓冲区里 */

    if (load_keyspec(specpath) < 0) return 2;

    nfc_context *ctx;
    nfc_init(&ctx);
    if (!ctx) { printf("ERR nfc_init\n"); return 2; }
    /* connstring 传 NULL：走 LIBNFC_DEFAULT_DEVICE（后端在 tool_env() 里设好） */
    nfc_device *pnd = nfc_open(ctx, NULL);
    if (!pnd) { printf("ERR no device\n"); nfc_exit(ctx); return 2; }
    if (nfc_initiator_init(pnd) < 0) {
        printf("ERR initiator_init: %s\n", nfc_strerror(pnd));
        nfc_close(pnd); nfc_exit(ctx); return 2;
    }

    nfc_target nt;
    uint8_t uid4[4] = { 0 };
    if (reselect(pnd, &nt, uid4) < 0) {
        printf("ERR no tag\n");
        nfc_close(pnd); nfc_exit(ctx); return 2;
    }
    if (nt.nti.nai.szUidLen < 4) {
        printf("ERR bad uid length\n");
        nfc_close(pnd); nfc_exit(ctx); return 2;
    }
    int sak = nt.nti.nai.btSak;
    int nblocks = card_blocks(sak), nsec = sector_count(sak);
    size_t need_bytes = (size_t)nblocks * BLOCK_BYTES;

    /* write 模式要把 dump 整个读进来 */
    uint8_t *dump = NULL;
    if (mode == M_WRITE) {
        FILE *fd = fopen(dumppath, "rb");
        if (!fd) { printf("ERR cannot open dump: %s\n", dumppath); nfc_close(pnd); nfc_exit(ctx); return 2; }
        dump = malloc(need_bytes);
        if (!dump) { fclose(fd); printf("ERR out of memory\n"); nfc_close(pnd); nfc_exit(ctx); return 2; }
        size_t got = fread(dump, 1, need_bytes, fd);
        fclose(fd);
        if (got != need_bytes) {
            printf("ERR dump size mismatch: got %zu, need %zu\n", got, need_bytes);
            free(dump); nfc_close(pnd); nfc_exit(ctx); return 2;
        }
    }

    /* 逐扇区跑：每个扇区把候选密钥逐个试，认证过就动手，失败换下一把 */
    if (mode == M_FORMAT || mode == M_WRITE) {
        const char *tag = (mode == M_FORMAT) ? "FMT" : "WRT";
        int ok_sectors = 0, uid_wrote = 0;
        for (int s = 0; s < nsec; s++) {
            int first, count;
            sector_range(sak, s, &first, &count);
            if (first + count > nblocks) break;
            if (!NCAND[s]) { printf("%s %d SKIP\n", tag, s); continue; }

            int done = 0, authed = 0, uidfail = 0;
            for (int c = 0; c < NCAND[s] && !done; c++) {
                int failblock = -1;
                uidfail = 0;
                int r = (mode == M_FORMAT)
                    ? try_format_sector(pnd, &nt, first, count, CANDS[s][c].key,
                                        CANDS[s][c].keyb, uid4, &failblock)
                    : try_write_sector(pnd, &nt, first, count, CANDS[s][c].key,
                                       CANDS[s][c].keyb, uid4, dump, &failblock,
                                       &uidfail);
                if (r == 0) {
                    printf("%s %d OK ", tag, s);
                    print_key(CANDS[s][c].keyb ? 'B' : 'A', CANDS[s][c].key);
                    printf("\n");
                    if (mode == M_WRITE && s == 0 && !uidfail) uid_wrote = 1;
                    ok_sectors++;
                    done = 1;
                } else if (r == -2) {
                    continue;                    /* 这把认证不过，换下一把 */
                } else if (r == -1) {
                    printf("ERR tag removed\n");
                    free(dump); nfc_close(pnd); nfc_exit(ctx); return 2;
                } else {
                    authed = 1;                  /* 认证过了但写不进去 */
                    if (failblock >= 0) printf("BLOCKFAIL %d\n", failblock);
                }
            }
            if (!done) printf("%s %d %s\n", tag, s, authed ? "WRITEF" : "NOAUTH");
        }
        if (mode == M_WRITE) printf("UID %d\n", uid_wrote);
        printf("DONE %d/%d\n", ok_sectors, nsec);
        free(dump);
        nfc_close(pnd);
        nfc_exit(ctx);
        return 0;
    }

    /* ---- read ---- */
    dump = calloc(need_bytes, 1);
    if (!dump) { printf("ERR out of memory\n"); nfc_close(pnd); nfc_exit(ctx); return 2; }

    int read_blocks = 0;
    for (int s = 0; s < nsec; s++) {
        int first, count;
        sector_range(sak, s, &first, &count);
        if (first + count > nblocks) break;
        if (!NCAND[s]) { printf("SECTOR %d SKIP\n", s); continue; }

        int used = -1;
        const uint8_t *ukey = NULL;
        for (int c = 0; c < NCAND[s]; c++) {
            if (reselect(pnd, &nt, uid4) < 0) break;
            if (auth_block(pnd, (uint8_t)first, CANDS[s][c].key, uid4,
                           CANDS[s][c].keyb) >= 0) {
                used = CANDS[s][c].keyb;
                ukey = CANDS[s][c].key;
                break;
            }
        }
        if (used < 0) {
            printf("SECTOR %d FAIL\n", s);
            continue;
        }
        printf("SECTOR %d ", s);
        print_key(used ? 'B' : 'A', ukey);
        printf("\n");

        int trailer_read = 0;
        for (int i = 0; i < count; i++) {
            int b = first + i;
            uint8_t rx[32];
            int ok = 0;
            for (int attempt = 0; attempt < 2 && !ok; attempt++) {
                if (attempt) {            /* 读失败后认证状态没了：重选卡 + 重新认证 */
                    if (reselect(pnd, &nt, uid4) < 0) break;
                    if (auth_block(pnd, (uint8_t)first, ukey, uid4, used) < 0) break;
                }
                if (mifare_cmd(pnd, 0x30, (uint8_t)b, NULL, 0, rx, sizeof rx) == 16) {
                    memcpy(dump + (size_t)b * BLOCK_BYTES, rx, BLOCK_BYTES);
                    ok = 1;
                }
            }
            if (!ok) { printf("BLOCKFAIL %d\n", b); continue; }
            read_blocks++;
            if (i == count - 1) trailer_read = 1;
        }

        /* 尾块读出来 KeyA 恒为 0（读保护），KeyB 也常是 0。回填成已知密钥，
         * 否则这个 dump 拿去写卡会把新卡的 KeyA 写成全 0。 */
        if (trailer_read) {
            uint8_t *tb = dump + (size_t)(first + count - 1) * BLOCK_BYTES;
            if (HAS_A[s]) memcpy(tb, FIRST_A[s], 6);
            if (HAS_B[s]) memcpy(tb + 10, FIRST_B[s], 6);
        }
    }

    FILE *fo = fopen(outpath, "wb");
    if (!fo) {
        printf("ERR cannot write %s\n", outpath);
        free(dump); nfc_close(pnd); nfc_exit(ctx); return 2;
    }
    fwrite(dump, 1, need_bytes, fo);
    fclose(fo);
    printf("DONE %d/%d\n", read_blocks, nblocks);

    free(dump);
    nfc_close(pnd);
    nfc_exit(ctx);
    return 0;
}

