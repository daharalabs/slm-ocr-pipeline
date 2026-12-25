# Benchmarks

Every score, speed and cost of ours on this page comes from a **result file** under [`results/`](https://github.com/daharalabs/slm-ocr-pipeline/blob/main/results/README.md), which records one **run**: what ran, on what, the commands and what was measured. The exception is the published reference figures, which are other people's: the generator keeps each with its source, and the page labels it as published. The part below between the two `gen:results` comments is generated from those files by `just bench-chart`; `just readme-check`, which CI runs, fails when it differs from them.

## Reading the chart

- **One point per system**, on one **engine** and **recogniser** revision: its OmniDocBench overall score from its accuracy run, against its engine cost from its throughput run, our **pipeline**'s with 32 recognition requests in flight at most and the GLM-OCR SDK **baseline**'s as shipped.
- **Engine cost per 1,000 pages** is the price of the engine's container alone, warm, at what it requests and before credits. Layout detection on the client's computer is not priced, so this is not the whole cost of the compute that parses the pages. The price at the container's limits is given beside it as the upper bound, since CPU and memory are billed on the higher of what is requested and what is used.
- **Saturation.** A point says whether the engine was saturated over the measured window. Where it was not, something else limited the rate, and the engine was partly idle.
- **Published figures** are other people's. They are shown only as reference marks, each with its source, and are never drawn as points.

## Results

<!-- gen:results -->
No result file is committed yet, so there is no score, cost or chart to show.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/accuracy-cost-dark.svg">
  <img alt="An empty accuracy-versus-cost chart: no figures yet, because no system has both an OmniDocBench overall score and an engine cost in the result files." src="assets/accuracy-cost-light.svg" width="100%">
</picture>
<!-- /gen:results -->
