/* nfcblock - one-block MIFARE Classic read/write on top of libnfc (raw frames).
 * Usage:
 *   nfcblock uid
 *   nfcblock read  <block> <keyhex12> [A|B]
 *   nfcblock write <block> <keyhex12> <32hex> [A|B]
 * Prints "OK ..." on success, "ERR <msg>" on failure.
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

static int do_auth(nfc_device *pnd, uint8_t block, const uint8_t *key, int keyb) {
    uint8_t tx[9];
    uint8_t rx[32];
    tx[0] = keyb ? 0x61 : 0x60;
    tx[1] = block;
    memcpy(tx + 2, key, 6);
    int r = nfc_initiator_transceive_bytes(pnd, tx, 9, rx, sizeof(rx), 500);
    return r >= 0 ? 0 : -1;
}

int main(int argc, char **argv) {
    if (argc < 2) { printf("ERR usage\n"); return 1; }
    nfc_context *ctx;
    nfc_init(&ctx);
    if (!ctx) { printf("ERR nfc_init\n"); return 1; }
    nfc_device *pnd = nfc_open(ctx, NULL);
    if (!pnd) { printf("ERR no device\n"); nfc_exit(ctx); return 1; }
    if (nfc_initiator_init(pnd) < 0) {
        printf("ERR initiator: %s\n", nfc_strerror(pnd));
        nfc_close(pnd); nfc_exit(ctx); return 1;
    }
    nfc_modulation nm;
    nm.nmt = NMT_ISO14443A;
    nm.nbr = NBR_106;
    nfc_target nt;
    int n = nfc_initiator_select_passive_target(pnd, nm, NULL, 0, &nt);
    if (n <= 0) {
        printf("ERR no card: %s\n", nfc_strerror(pnd));
        nfc_close(pnd); nfc_exit(ctx); return 1;
    }
    if (!strcmp(argv[1], "uid")) {
        printf("OK ");
        for (int i = 0; i < nt.nti.nai.szUidLen; i++) printf("%02X", nt.nti.nai.abtUid[i]);
        printf(" SAK=%02X\n", nt.nti.nai.btSak);
        nfc_close(pnd); nfc_exit(ctx); return 0;
    }
    if (argc < 4) { printf("ERR usage\n"); nfc_close(pnd); nfc_exit(ctx); return 1; }
    int block = (int)strtol(argv[2], NULL, 0);
    uint8_t key[6];
    if (hex2bin(argv[3], key, 6) != 0) { printf("ERR bad key\n"); nfc_close(pnd); nfc_exit(ctx); return 1; }
    int keyb = 0;
    if (!strcmp(argv[1], "write")) {
        if (argc >= 6 && (argv[5][0] == 'B' || argv[5][0] == 'b')) keyb = 1;
    } else if (argc >= 5 && (argv[4][0] == 'B' || argv[4][0] == 'b')) {
        keyb = 1;
    }

    if (!strcmp(argv[1], "write")) {
        if (argc < 5) { printf("ERR usage\n"); nfc_close(pnd); nfc_exit(ctx); return 1; }
        uint8_t data[16];
        if (hex2bin(argv[4], data, 16) != 0) { printf("ERR bad data\n"); nfc_close(pnd); nfc_exit(ctx); return 1; }
        uint8_t tx[18], rx[8];
        tx[0] = 0xA2; tx[1] = (uint8_t)block;
        memcpy(tx + 2, data, 16);
        int r;
        for (int attempt = 0; attempt < 2; attempt++) {
            if (do_auth(pnd, (uint8_t)block, key, keyb) != 0) {
                printf("ERR auth\n"); nfc_close(pnd); nfc_exit(ctx); return 1;
            }
            r = nfc_initiator_transceive_bytes(pnd, tx, 18, rx, sizeof(rx), 500);
            if (r >= 0) { printf("OK written\n"); nfc_close(pnd); nfc_exit(ctx); return 0; }
        }
        printf("ERR write: %s\n", nfc_strerror(pnd));
        nfc_close(pnd); nfc_exit(ctx); return 1;
    }

    /* read */
    uint8_t tx[2] = { 0x30, (uint8_t)block };
    uint8_t rx[32];
    for (int attempt = 0; attempt < 2; attempt++) {
        if (do_auth(pnd, (uint8_t)block, key, keyb) != 0) {
            printf("ERR auth\n"); nfc_close(pnd); nfc_exit(ctx); return 1;
        }
        int r = nfc_initiator_transceive_bytes(pnd, tx, 2, rx, sizeof(rx), 500);
        if (r == 16) {
            printf("OK ");
            for (int i = 0; i < 16; i++) printf("%02X", rx[i]);
            printf("\n");
            nfc_close(pnd); nfc_exit(ctx); return 0;
        }
        if (r < 0 && attempt == 1) {
            printf("ERR read: %s\n", nfc_strerror(pnd));
            nfc_close(pnd); nfc_exit(ctx); return 1;
        }
    }
    printf("ERR read: short\n");
    nfc_close(pnd); nfc_exit(ctx); return 1;
}
