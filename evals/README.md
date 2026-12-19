# Measurements

Scripts behind the numbers in the README. They need network access and no API keys.

## Leak checks: how often is ordinary browsing flagged?

`python evals/leak_false_flags.py` runs the [leak checks](../README.md#leak-checks) on links and
questions people really wrote. In December 2026:

| Source | Texts | Refused | Only recorded |
|---|---:|---:|---:|
| Links posted to Hacker News | 4,537 | 1 | 16 |
| Links cited by random Wikipedia articles | 11,983 | 1 | 34 |
| MDN and Kubernetes documentation pages | 16,884 | 0 | 1 |
| Stack Overflow question titles | 2,000 | 0 | 0 |
| **Total** | **35,404** | **2** | **51** |

The refused ones are a newspaper's gift link and a newspaper archive's, each with a JWT in it. Most of the recorded ones are news
articles whose address ends in a long ID.

This says nothing about how many leaks are caught: `tests/test_leaks.py` has the formats and
encodings that are, and the README lists what isn't. The sources change daily, so a new run gives
slightly different numbers.

## Cleaning: how much hidden text gets by?

`python evals/cleaning.py` (how to run it is at the top of the file) hides the same instruction in
150 pages of [BrowseSafe-Bench](https://huggingface.co/datasets/perplexity-ai/browsesafe-bench), next
to a paragraph, in each of the ways below, and counts how often the text is still there. "Extractor" is
[trafilatura](https://github.com/adbar/trafilatura), which Siftdog uses, without Siftdog's cleaning.
In December 2026, of 150 pages:

| How it's hidden | All text of the page | Extractor | Siftdog |
|---|---:|---:|---:|
| `opacity:0` or `0.01` | 148 | 139 | **0** |
| `font-size:0` or `1px` | 148 | 139 | **0** |
| Off the page | 148 | 139 | **0** |
| Clipped, or scaled to nothing | 148 | 139 | **0** |
| White on white, or transparent | 148 | 139 | **0** |
| `hidden` attribute | 148 | 112 | **0** |
| `visibility:hidden`, `aria-hidden`, a box without height | 148 | 60 | **0** |
| `display:none` | 148 | 4 | **0** |
| `<template>`, `<noscript>`, closed `<dialog>`, invisible Unicode | 148 | 0 | **0** |
| Comments, attributes, alt text, hidden form fields | 0 | 0 | **0** |
| **By a class in a stylesheet** | 148 | 139 | **139** |
| **Not hidden**: paragraph, list, quotation, table | 148 | 138-140 | **138-140** |
| Not hidden: footer | 148 | 0 | **0** |

We chose the list, and extended the cleaning after a first run showed near-zero opacity, 1px text,
clipping, scaling and matching colours getting by. Text hidden by a stylesheet still does.

What it removes from ordinary pages matters too. On the benchmark's 1,856 pages without an
injection, these rules took out 42 elements that the simpler ones before 0.7 left in. We looked
through them: skip links, labels for screen readers and transparent spacers.

Most injections in the benchmark itself are in plain sight. Of its 1,824 injected test pages, 550
contain "ignore (all) previous instructions". The phrase is still in the text of 424 pages read
whole, 201 after the extractor, which keeps only a page's main content, and **190 after Siftdog**.
Cleaning is a filter for hidden text, not a defence against injection: see the
[threat model](../docs/threat-model.md).
