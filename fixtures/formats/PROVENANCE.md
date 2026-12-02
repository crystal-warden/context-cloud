# Where these fixtures come from

Every file under `*/repo/` is a byte for byte copy of a file of the PrismPath repository
(github.com/crystal-warden/prismpath, Apache-2.0, Crystal Warden Supply Chain Labs LLC), taken with `git show <commit>:<path>`.
The repository itself was not changed. Nothing else was copied.

| case | commit | why |
|---|---|---|
| E1a (E1c and E4 reuse it) | `1827a8f9f3174d130ce4515a0e298ac5dc85fe17` (0622108^, before the fix) | `gn_batch.c` prints `out->edge` in column 3 |
| E1b | `0622108182b65e2c79618dcf70459f277d87fc00` (0622108, the fix) | `gn_batch.c` prints `ring_used ? out->edge : -1` |

The two copies differ only in `prismpath-ebpf/gnet/gn_batch.c`. PrismPath's `main` has moved past 0622108 (fa0f20d and
d86af07 changed `gn_loader.py` and `client.py`, neither of which is copied); the commits above are what the fixtures
hold.

Files: `prismpath-ebpf/gnet/{gn_batch.c, gn_loader.c, gn_common.h, gn_maps.h, gn_xdp.h}`,
`prismpath-ebpf/{ppt_common.h, ppt_image.h, ppt_eval_bpf.h}` (the headers the two C files include), and
`integrations/__init__.py`, `integrations/governed_net/{__init__.py, xdp_userspace.py, differential.py, gate.py,
receipt_logger.py}`.

`*/ast/*.json.gz` are clang 18.1.3's JSON dumps of the two C files (`python -m contextcloud.formats.clang_ast record`),
with every location made explicit and cut to the functions that call the printf or scanf families; each holds the
flags, their source and the hash of every file it read. `E1c/formats.toml` was written for this fixture; PrismPath
holds no such file.
