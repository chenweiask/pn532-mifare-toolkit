/* nfcuid - 单块读写，用 libnfc 的 mifare 命令层（认证按 MF 标准走 CRC/parity）。
 * 用法:
 *   nfcuid read  <block> <keyhex12> [A|B]
 *   nfcuid write <block> <keyhex12> <32hex> [A|B]
 *   nfcuid uid
 * 成功打印 OK ...，失败打印 ERR <msg>。
 */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <nfc/nfc.h>

static int hex2bin(const char *s, uint8_t *out, int n) {
    if ((int)strlen(s) != n * 2) return -1;
    for (int i = 0; i < n; i++) {
        unsigned v;
        if (sscanf(s + i * 2, "%2x", &v) != 1) return -1;
        out[i] = (uint8_t)v;
    }
    return 0;
}

int main(int argc, char **argv) {
    if (argc < 2) { printf("ERR usage\n"); return 1; }
    nfc_context *ctx;
    nfc_init(&ctx);
    if (!ctx) { printf("ERR nfc_init\n"); return 1; }
    nfc_connstring cs[8];
    size_t n = nfc_list_devices(ctx, cs, 8);
    if (n == 0) { printf("ERR no device\n"); nfc_exit(ctx); return 1; }
    nfc_device *pnd = nfc_open(ctx, cs[0]);
    if (!pnd) { printf("ERR open\n"); nfc_exit(ctx); return 1; }
    if (nfc_initiator_init(pnd) < 0) { printf("ERR initiator_init\n"); nfc_close(pnd); nfc_exit(ctx); return 1; }

    nfc_target nt;
    const nfc_modulation nm = { .nmt = NMT_ISO14443A, .nbr = NBR_106 };
    if (nfc_initiator_select_passive_target(pnd, nm, NULL, 0, &nt) <= 0) {
        printf("ERR no tag\n"); nfc_close(pnd); nfc_exit(ctx); return 1;
    }
    printf("OK uid=%s\n", nt.nti.nai.abtUid[0] ? "" : "");
    for (int i = 0; i < nt.nti.nai.szUidLen; i++) printf("%02X", nt.nti.nai.abtUid[i]);
    printf("\n");

    if (argc < 4) { nfc_close(pnd); nfc_exit(ctx); return 0; }
    int block = (int)strtol(argv[2], NULL, 0);
    uint8_t key[6];
    if (hex2bin(argv[3], key, 6) != 0) { printf("ERR bad key\n"); nfc_close(pnd); nfc_exit(ctx); return 1; }
    int keyb = (argc >= 6 && (argv[5][0] == 'B' || argv[5][0] == 'b'));
    if (!strcmp(argv[1], "read") && argc >= 5 && (argv[4][0] == 'B' || argv[4][0] == 'b')) keyb = 1;

    mifare_param mp;
    memset(&mp, 0, sizeof mp);
    memcpy(mp.mpa.abtAuthKey, key, 6);
    if (nfc_initiator_mifare_cmd(pnd, keyb ? MC_AUTH_B : MC_AUTH_A, (uint8_t)block, &mp) < 0) {
        printf("ERR auth\n"); nfc_close(pnd); nfc_exit(ctx); return 1;
    }

    if (!strcmp(argv[1], "write")) {
        if (argc < 5) { printf("ERR usage\n"); nfc_close(pnd); nfc_exit(ctx); return 1; }
        if (hex2bin(argv[4], mp.mpd.abtData, 16) != 0) {
            printf("ERR bad data\n"); nfc_close(pnd); nfc_exit(ctx); return 1;
        }
        if (nfc_initiator_mifare_cmd(pnd, MC_WRITE, (uint8_t)block, &mp) < 0) {
            printf("ERR write\n"); nfc_close(pnd); nfc_exit(ctx); return 1;
        }
        printf("OK wrote block %d\n", block);
    } else {
        if (nfc_initiator_mifare_cmd(pnd, MC_READ, (uint8_t)block, &mp) < 0) {
            printf("ERR read\n"); nfc_close(pnd); nfc_exit(ctx); return 1;
        }
        printf("OK ");
        for (int i = 0; i < 16; i++) printf("%02x", mp.mpd.abtData[i]);
        printf("\n");
    }
    nfc_close(pnd);
    nfc_exit(ctx);
    return 0;
}
