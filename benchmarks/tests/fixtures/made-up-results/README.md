# Made-up result files

**Nothing here was measured.** These files are written by hand to test the chart and the benchmark page (`slm_ocr_bench.charts`). Their scores, rates and costs are invented, their system, engine and recogniser carry `fixture` in their names, and they are dated 2000-01-01. OmniDocBench's version and scorer commit are the real ones, because the published figure is drawn only beside runs of them.

They are laid out as `results/` is, and belong only here: a chart or a page drawn from them is never committed, and they are never copied under `results/` outside a test's own temporary directory. A test of the committed results fails on one that is.
