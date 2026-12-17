"""Code intelligence: navigation and search over git worktrees.

- `index.py`   shared, content-addressed index per repository (symbols + trigram full text), baseline snapshot of
               the main branch and a delta per worktree;
- `treesitter.py` symbol extraction (tree-sitter), usage categories, fallback type hierarchy;
- `lsp.py`     LSP client and a pool of language servers per (language, worktree);
- `languages.py` pluggable language specs (Java and Kotlin come as plugins: nspace/plugins/lang_*.py);
- `search.py`  ripgrep / git grep fallback while the index is incomplete;
- `service.py` the API the HTTP routes, MCP tools and frontends use.
"""
