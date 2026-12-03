# Draft comment for Gentleman-Programming/engram#392

> **DRAFT — do not post without the author's review.** Nothing here has been published.

---

Thanks for considering this, and for Engram: local-first memory with an explicit cloud has been great to work with.

I understand per-project routing is not planned. For people who do need it (work memories in a company cloud, personal projects in their own, or one cloud per client), I wrote a small companion tool as a workaround. It is unofficial and uses only Engram's public CLI: <https://github.com/manelrv/engram-bridge> (link valid once published).

Approach, per listed project:

1. `engram export --project` from the active (source) store, which is only read;
2. `engram import` into a second store that has its own cloud server and token;
3. `engram sync --cloud --project` from that second store, plus `engram cloud upgrade remirror` when an import updated existing records.

It refuses to bridge a project that the source store already replicates to its own cloud, and it never lets one target's token reach another store.

One fragility: a few fields only exist in human-readable output (`Server:` and `Project enrollment:` from `engram cloud status`, the `N imported, M updated, K skipped` line from `engram import`, the project table from `engram projects list`, the `unknown project` error from `engram export`, and `engram version`). The tool pins Engram `>=3.7,<4` and fails closed on anything it does not recognize, but parsing text is brittle for both sides.

Question: would a machine-readable `--json` output for `engram cloud status`, `engram import`, `engram projects list`, `engram export` errors and `engram version` be welcome? External tools could then stop parsing text, and you would be free to reword messages. I'm happy to contribute a PR if that sounds reasonable; tell me the shape you would prefer.

Thanks again!
