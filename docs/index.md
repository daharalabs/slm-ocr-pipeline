# slm-ocr-pipeline

A self-hosted service that turns PDFs and images into Markdown and structured **elements**, using small open-weight models. It re-implements a public course repository, the **reference**, from scratch. It publishes only figures it has measured, with the hardware, versions and command that produced them.

The [repository](https://github.com/daharalabs/slm-ocr-pipeline) holds the code, the [status of each milestone](https://github.com/daharalabs/slm-ocr-pipeline/blob/main/README.md#06--status), the [plans](https://github.com/daharalabs/slm-ocr-pipeline/tree/main/plans) and the [glossary](https://github.com/daharalabs/slm-ocr-pipeline/blob/main/GLOSSARY.md), which defines the terms in **bold**.

## Where to start

| To | Read |
|---|---|
| Parse a document from the command line | [The pipeline and `slm-ocr parse`](pipeline.md) |
| Follow the Kubernetes target | [The Kubernetes target](kubernetes.md), [the API](api.md), [the worker](worker.md) and [the job store](job-store.md) |
| Run engines on Modal | [Running on Modal](modal.md) |
| Let an agent parse a local file | [The MCP tool](mcp.md) |
| Develop without a GPU | [The engine simulator](simulator.md) and [the contract suite](contract.md) |
| Read the benchmarks | [Benchmarks](benchmarks.md) |
| See why it is built this way | [Deviations from the reference](deviations.md) and the decision records |
