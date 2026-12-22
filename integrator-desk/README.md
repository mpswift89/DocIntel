# Integrator Desk

A Mac app to run an AI integration business on three platforms: [CargaMesh](../cargamesh), [DocIntel](https://github.com/mpswift89/DocIntel) and
[Support AI Lab](../llm-round2-lab). It is a small CRM (customers, requests, board), a set of guides for users and
developers, and 31 solved customer requests with the exact code change.

```sh
make run      # build, install in /Applications, open
make test     # unit tests
make verify   # prove all the cases again after the projects change
```

Needs macOS 15, Xcode, `xcodegen` and `uv` (`brew install xcodegen uv`), and the three projects next to this folder.
In the DocIntel repository they already are: DocIntel is the folder above, and the other two are beside this one. The guides
write paths as `~/AIJOB/<project>`; use the place where you cloned them.

## What is here

| Path | What |
|---|---|
| `content/cases/*.md` | The solved cases: request, questions, find/replace steps, test, message to the customer |
| `content/guides/*.md` | The guides, in English and Spanish |
| `content/verified.json` | Date and diff of each proof. A case that changes after its proof loses its badge |
| `tools/desk.py` | Proves cases, makes practice copies, writes `App/Resources/content.json`. `python3 tools/desk.py -h` |
| `DeskKit/` | Data, search, Markdown, code comparison. No interface, all tested |
| `App/` | The SwiftUI screens |

## Add a case

1. Copy the case in `content/cases/` that is most similar, and give it the next number.
2. `python3 tools/desk.py verify CM-15 --quick` until it passes, then again without `--quick`: that runs the project's
   complete test suite and saves the proof.
3. `make content`. The app reads the new file the next time it opens. No build is needed.

## Good to know

- The app and the tool only read the real projects. Copies go to `../practice/<case>`.
- When you apply a case to a real project, later cases that touch the same lines can stop matching. The app marks those
  steps **Changed**, and `make verify` lists them.
- Your customers and requests are in `~/Library/Application Support/Integrator Desk/book.json`, not in this folder.
  Export a copy from the File menu.
- The build is signed for this Mac only. Giving it to someone else needs a Developer ID certificate and notarization.
- Launch options for trying things: `-book <file>` uses another data file, `-open case:CM-02` opens one page.
