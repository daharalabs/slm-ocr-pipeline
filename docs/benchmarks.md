# Benchmarks

This project measures quality on two public **benchmarks**, OmniDocBench and olmOCR-bench, each with its official scorer. No score is published here yet. The [milestone 5 breakdown](../plans/milestone-05-evaluation-harness.md) sets out what will be measured and how; the [result files](../results/README.md) are where every figure will come from.

## The datasets

Neither dataset is part of this repository. The harness downloads each one when it is asked to, from the Hugging Face Hub at a pinned revision, and the project never redistributes either of them ([ADR 0005](adr/0005-licence-and-terms-constraints.md)).

| Benchmark | What it is, as its card describes it | Dataset and pinned revision | Disk |
|---|---|---|---|
| OmniDocBench, version v1.6 | 1,651 pages of 10 document types, scored on their text, tables, formulas and reading order | [`opendatalab/OmniDocBench`](https://huggingface.co/datasets/opendatalab/OmniDocBench/tree/aa1ee96d106dbe53d0ae59474d75c6e6d9b53fec) at `aa1ee96d106dbe53d0ae59474d75c6e6d9b53fec` | 1,550,688,430 bytes (about 1.6 GB) in 1,662 files |
| olmOCR-bench | 1,403 PDF files with 7,010 unit tests of what a good conversion to Markdown keeps; English | [`allenai/olmOCR-bench`](https://huggingface.co/datasets/allenai/olmOCR-bench/tree/54a96a6fb6a2bd3b297e59869491db4d3625b711) at `54a96a6fb6a2bd3b297e59869491db4d3625b711` | 356,940,588 bytes (about 357 MB) in 1,418 files |

### Licences and terms

**OmniDocBench.** The card declares no licence. Its copyright statement says:

> The dataset is for research purposes only and not for commercial use.

So its pages, its ground truth and anything that holds their text, the predictions and the scorer's per-sample files included, are neither committed nor published here.

**olmOCR-bench.** The card says:

> This dataset is licensed under ODC-BY-1.0. It is intended for research and educational use in accordance with AI2's [Responsible Use Guidelines](https://allenai.org/responsible-use).

The licence asks that what is published from the database says where it came from; [`NOTICE`](../NOTICE) credits it.

### Fetching

```
just bench-fetch omnidocbench
just bench-fetch olmocrbench
```

Each runs `slm-ocr-bench fetch <benchmark>`, which prints the directory it writes to, `~/.cache/slm-ocr/benchmarks/<benchmark>/<revision>/`, and writes nothing into the repository.

Every file has its size and SHA-256 in a committed manifest, in [`benchmarks/src/slm_ocr_bench/manifests/`](../benchmarks/src/slm_ocr_bench/manifests/). A file is downloaded over verified TLS from a URL that names the revision's commit (a redirect is followed only to the same host, `huggingface.co` or a host under `hf.co`), written under a temporary name, and renamed only once its size and SHA-256 are right. A file that is already there is hashed again, not trusted: if it is right it is kept, and if not it is fetched anew. A fetch that stops partway can be run again, and keeps the files it has.

[`scripts/dataset_manifest.py`](../scripts/dataset_manifest.py) makes the manifests from the Hub's API. The SHA-256 of a file in Git LFS is in the listing; the few files outside LFS, such as olmOCR-bench's tests and the READMEs, are downloaded to be hashed. No image or PDF is downloaded to make a manifest.

### OmniDocBench's pages over 10 MiB

Eight of OmniDocBench's page images are larger than the largest document the pipeline accepts by default, 10 MiB (10,485,760 bytes), which the API and `slm-ocr parse` also refuse. Parsed as they are, they would count against this project's pipeline and not against a system without the limit. The benchmark runs are therefore to raise the limit for them, so that every system reads the same input, and each result file will list them with the limit used (C117 in the [breakdown](../plans/milestone-05-evaluation-harness.md)). The list comes from the manifest's sizes:

| Page image | Bytes |
|---|---|
| `magazine_TheEconomist.2023.12.23_page_012.png` | 14,967,311 |
| `magazine_TheEconomist.2023.12.23_page_024.png` | 18,175,600 |
| `magazine_TheEconomist.2023.12.23_page_052.png` | 20,267,913 |
| `magazine_TheEconomist.2023.12.23_page_104.png` | 15,508,408 |
| `newspaper_The Guardian UK_0801@magazinesclubnew_page_048.png` | 11,210,828 |
| `page-4540d82a-19d8-44ef-8f18-6d42fdb2a2de.png` | 13,193,506 |
| `page-7a8cfa1e-c76b-4449-a38f-497648074cd1.png` | 17,381,439 |
| `page-8f6792bd-b5e4-435e-b1b0-1b2daa3f7234.png` | 11,559,162 |
