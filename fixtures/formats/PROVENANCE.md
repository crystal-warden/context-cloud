# Where these fixtures come from

Every file under `*/repo/` is written for these fixtures, and no file is copied from another project. The cases are
modelled on the failures the format checks were built to find, and each case's `expected.json` says what it models and
was labelled by hand before any extractor read the files.

`E1a` and `E1b` are one small program, before and after a fix. `device/frame_batch.c` and `device/frame_loader.c` each print
a 16 column decision line for a frame, and `reader/decision_reader.py` reads that line. They differ in one place:
`E1a` prints `out->edge` in column 3 of `frame_batch.c`, `E1b` prints `ring_used ? out->edge : -1`, as `frame_loader.c`
already does. `E1c` and `E4` reuse `E1a`'s files, with a declaration (`E1c/formats.toml`) and with the counters line.

`*/ast/*.json.gz` are clang 18.1.3's JSON dumps of the C files (`python -m contextcloud.formats.clang_ast record`), with
every location made explicit and cut to the functions that call the printf or scanf families. Each holds the flags, their
source and the hash of every file it read, and none holds a path of the machine that recorded it.
