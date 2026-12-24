"""The steps that turn a **document** into **elements**, and what they share.

One module per step: ``documents`` opens, checks and rasterises, ``triage`` is
page triage, ``layout`` is layout detection and ``recognition`` is recognition,
with its parts in ``profiles`` (the **recogniser profiles**), ``normalisation``
and ``engine_recogniser``; ``assembly`` makes the result and ``markdown`` its
Markdown. ``config`` holds the configuration of a whole run. ``check_document``
is no step: it is the program the API runs to judge a document. ``process_caps``
is how it, and the worker's parse process, cap themselves.
"""
