# Contracts are written first

Everything in this project is built against two files in `contracts/`: the OpenAPI document for the HTTP interface and the JSON Schema for a result. We write both by hand and treat them as the source of truth. Implementations are tested against them, and neither file is generated from an implementation.

The contract has more than one implementation, in two languages: the Kubernetes target's API in Rust, the Modal target and the pipeline in Python. It is also needed before any of them exists, so that they and the contract test suite can be built against it.

## Considered options

- **Generate the document from the Rust API (utoipa).** The document cannot drift from the code that serves it, and request and response types are written once. It makes the Kubernetes target the owner of the contract: the Python targets would follow whatever its code happens to produce, and a change to the contract would arrive as a change to Rust code. There would also be no document until the Rust API exists.
- **Generate the document from a Python application (FastAPI).** The same benefits and the same ownership problem with the languages swapped: the Rust API would be held to another implementation's types.
- **Generate from both and compare.** Two generated documents differ in names, descriptions and how each tool writes the same constraint, so comparing them needs a canonical document anyway.

## Consequences

- An implementation can drift from the document without a compiler noticing. The guard is the contract test suite (tasks 2.5 and 2.6 of the milestone 2 breakdown), which is black-box, checks every response body against the document's schemas and runs against every target; a change that no test reaches can still slip through.
- Types in Rust and Python are written by hand beside the document, so a change to the contract is made in more than one place.
- A change to the contract shows up in review as a change to `contracts/`, not as a side effect of a code change.
