"""Cross-language format contracts (docs/format-contracts.md): which programs write a line of text, which read it, and
whether the writers agree on every column.

    clang_ast   clang's JSON AST for a C file: the flags, the dump, its locations made explicit, a trimmed recording
    c_emits     the C producer sites (K1), from that AST
    py_reads    the Python consumer sites (K2) and what reads their fields (K5), from `ast`
    link        declared (formats.toml) and inferred links between sites (K3)
    contracts   the producers_disagree check (K4) and its words
    store       the format tables, beside the index's own
"""
