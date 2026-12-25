# About this site

This site is built from the Markdown in [`docs/`](https://github.com/daharalabs/slm-ocr-pipeline/tree/main/docs) with [MkDocs](https://www.mkdocs.org/) 1.6.1 and [Material for MkDocs](https://squidfunk.github.io/mkdocs-material/) 9.8.3, both pinned in the `docs` dependency group of [`pyproject.toml`](https://github.com/daharalabs/slm-ocr-pipeline/blob/main/pyproject.toml) and configured in [`mkdocs.yml`](https://github.com/daharalabs/slm-ocr-pipeline/blob/main/mkdocs.yml). It loads no font, script or style from another host.

## Building it

| Command | What it does |
|---|---|
| `just docs-serve` | Serves the site at <http://127.0.0.1:8000/slm-ocr-pipeline/> and rebuilds it as the sources change. |
| `just docs-build` | Builds it into `site/`. It fails on a broken link, on a page the navigation leaves out, and on a built page that loads anything from another host or a file the site does not hold. CI runs it. |

Writing a page:

- A new page goes into `nav` in `mkdocs.yml`.
- A Mermaid diagram fails the build. GitHub draws one itself, but the theme draws it with a script it fetches from unpkg.com.
- A link to anything outside `docs/` is its full URL on GitHub, such as `https://github.com/daharalabs/slm-ocr-pipeline/blob/main/GLOSSARY.md`, because the site holds only `docs/`: the strict build refuses a relative link that leaves it. `just readme-check`, which CI runs, resolves these URLs in the checkout, so a moved file or heading still fails.

The built site leaves out Material's search libraries for languages other than English (`assets/javascripts/lunr/`), some of which are under the MPL-1.1 and the LGPL. Search in English loads none of them.

## Publishing it

[`pages.yml`](https://github.com/daharalabs/slm-ocr-pipeline/blob/main/.github/workflows/pages.yml) builds the site on every push to `main`. It deploys to GitHub Pages only when the owner has set the repository variable `PAGES_DEPLOY` to `true` and the `github-pages` environment has a required reviewer, who approves each deployment.

One deployment is offered at a time. A newer push to `main` still builds, and its `deploy` job cancels the one waiting for approval, so the site on offer is that of the latest run to reach `deploy`; re-running an older run would offer the older site again. A push that reaches `deploy` while an approved deployment is under way cancels that deployment too: approve the newer one. This follows GitHub's documented behaviour of concurrency groups and has not been tried, since the site is not deployed.

## The tools' end of life

Material for MkDocs reaches end of life on 2027-05-05, with fixes for critical bugs and security until then ([its page on PyPI](https://pypi.org/project/mkdocs-material/), read 2026-12-25), and MkDocs 1.x is unmaintained. The path off them is [Zensical](https://zensical.org/docs/compatibility/mkdocs/), from Material's authors, which reads an existing `mkdocs.yml`. The site uses no MkDocs hook and no third-party plugin so that Zensical can take over; that has not been tried, and milestone 13 revisits it before the date ([C124 and owner question 6](https://github.com/daharalabs/slm-ocr-pipeline/blob/main/plans/milestone-05-evaluation-harness.md)).
