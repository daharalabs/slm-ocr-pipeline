"""The steps that turn a **document** into **elements**, and what they share.

One module per step: ``documents`` opens, checks and rasterises, ``triage`` is
page triage, ``layout`` is layout detection, ``recognition`` is recognition,
``assembly`` makes the result and ``markdown`` its Markdown. ``config`` holds the
configuration of a whole run.
"""
