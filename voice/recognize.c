/* Local, one-shot TinyASR wrapper. stdin: float32 mono 16 kHz, stdout: JSON per chunk. */
#include <stdio.h>
#include "tinyasr.h"

static void drain(tinyasr_file *file) {
    const char *piece;
    while ((piece = tinyasr_file_next(file)) != NULL) puts(piece);
}

int main(int argc, char **argv) {
    if (argc != 3) return 1;
    char err[512];
    tinyasr_models *model = tinyasr_load_file(argv[1], argv[2], err, sizeof err);
    if (!model) return 2;
    tinyasr_file *file = tinyasr_file_new(model, "ru", 8, err, sizeof err);
    if (!file) return 3;
    tinyasr_file_set_context(file, "Джарвис",
        "Пинтерест Пинтересту Пинтереста пины пинам партнёры партнёрам тренды промпт автопостинг",
        "напомни завтра послезавтра сводка статистика расписание", 1.5f);
    float samples[16000];
    size_t n;
    while ((n = fread(samples, sizeof(float), 16000, stdin)) > 0) {
        tinyasr_file_push(file, samples, n);
        drain(file);
    }
    tinyasr_file_finish(file);
    drain(file);
    tinyasr_file_free(file);
    tinyasr_free(model);
    return ferror(stdin) ? 4 : 0;
}
