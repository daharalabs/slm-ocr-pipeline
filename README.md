# slm-ocr-pipeline

A self-hosted service that turns PDFs and images into Markdown and structured elements, using small open-weight models. Built to be measured: every quality, speed and cost figure it reports will be reproducible.

**Status:** under construction. The contracts and the document pipeline are in place: `slm-ocr parse` turns a PDF, PNG or JPEG into Markdown and elements. So far its engine has only been a [simulator](docs/simulator.md), so its recognition quality, speed and cost are not yet measured; serving a real recogniser on a GPU is milestone 4. The [milestone plan](plans/02-milestones.md) shows what is being built and in what order.

## Project documents

The plans, decisions and working rules are kept in the repository.

| Document | What it holds |
|---|---|
| [Milestone plan](plans/02-milestones.md) | The thirteen milestones: their order, scope and the evidence that ends each one |
| [Pipeline](docs/pipeline.md) | What `slm-ocr parse` does to a document, and how to run and configure it |
| [Contracts](contracts/) | The HTTP contract (OpenAPI 3.1), the versioned output schema, and examples |
| [Contract suite](docs/contract.md) | How to check any target against the contract |
| [API](docs/api.md) | The Kubernetes target's HTTP API, in Rust: how to configure and run it |
| [Job store](docs/job-store.md) | Where the API and the worker keep documents and jobs, and the layout both follow |
| [Simulator](docs/simulator.md) | The engine stand-in that the tests and CI use instead of a GPU |
| [Milestone 3 task breakdown](plans/milestone-03-pipeline.md) | The completed pipeline milestone, released as `v0.3.0` |
| [Milestone 2 task breakdown](plans/milestone-02-contracts.md) | The completed contracts milestone, released as `v0.2.0` |
| [Milestone 1 task breakdown](plans/milestone-01-foundation.md) | The completed foundation milestone, released as `v0.1.0` |
| [Settled decisions](plans/01-decisions.md) | Every design decision agreed so far, by ID |
| [Decision records](docs/adr/) | Why the surprising decisions were made |
| [Deviations from the reference](docs/deviations.md) | Every place this project deliberately differs from the reference, and why |
| [Reference analysis](plans/00-reference-analysis.md) | A study of the reference (the course repository credited below): what it does, its defects by ID, and the recognisers, benchmarks and licences around it |
| [Glossary](GLOSSARY.md) | The project's vocabulary |
| [Contributing](CONTRIBUTING.md) | How a change reaches `main` |
| [`CLAUDE.md`](CLAUDE.md) | The same workflow as instructions for AI coding agents. [`AGENTS.md`](AGENTS.md) is a symbolic link to it, for agents that read that name |

## Credit

This project is an independent, from-scratch re-implementation of the system taught in the [Production-Grade SLM-Powered OCR Course](https://github.com/neural-maze/production-ocr-course) by The Neural Maze (Miguel Otero Pedrido and Antonio Zarauz Moreno). It follows that course's architecture and learning path. Where it departs from the course's design, the reason is recorded.

## Licence

Apache-2.0. See [`LICENSE`](LICENSE) and [`NOTICE`](NOTICE).
