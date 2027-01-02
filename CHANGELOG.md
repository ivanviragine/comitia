# Changelog

## Upgrading to Comitia 2

### Breaking changes

* Replace 0.x recipe formats, standalone panels and journal imports with named participants, an exchange and explicit outputs. Move `panels:` out of `.comitia.yml` before setup. Keep the old environment for reading historical runs and journals. See [Upgrading from 0.x](README.md#upgrading-from-0x).
* Choose a lead explicitly for consultations and panels. Only a lead with `authority: decide` can issue a binding decision. A single optional synthesizer writes the requested sections together.

### Features

* Run independent reviews, consultations, panels, discussions, debates, critiques and Delphi estimates with human or AI participants. The CLI, Python API and browser share the same checked plan.
* Chair a panel in the local browser, direct questions with mentions, inspect evidence and build recipes with a form or YAML.
* Resume interrupted runs, recheck findings against revised material and produce new outputs from permitted evidence in a sealed exchange.
* Inspect provider access, session limits and shared quota before approval. Use `comitia --version` to check the installed version and `comitia setup --skill-only` to install the discussion skill while preserving local edits.

## [2.10.0](https://github.com/ivanviragine/comitia/compare/v2.9.0...v2.10.0) (2027-01-02)


### Features

* let an installed tool stand in for a missing one ([#90](https://github.com/ivanviragine/comitia/issues/90)) ([9b38fef](https://github.com/ivanviragine/comitia/commit/9b38fef84acc7bead0411d4eb4b1994b7a26029c))

## [2.9.0](https://github.com/ivanviragine/comitia/compare/v2.8.2...v2.9.0) (2027-01-02)


### Features

* **stats:** show Comitia cost coverage and backfill with Crossby 0.100.0 ([#88](https://github.com/ivanviragine/comitia/issues/88)) ([17909a0](https://github.com/ivanviragine/comitia/commit/17909a0fcadae5af597dfa3ba5176220bb26c23d))

## [2.8.2](https://github.com/ivanviragine/comitia/compare/v2.8.1...v2.8.2) (2027-01-01)


### Bug Fixes

* **docs:** clarify Comitia recipe requirements and repair package links ([#86](https://github.com/ivanviragine/comitia/issues/86)) ([45f0141](https://github.com/ivanviragine/comitia/commit/45f0141ead5e225b0a0245f6bd5efc1d7cdee48d))

## [2.8.1](https://github.com/ivanviragine/comitia/compare/v2.8.0...v2.8.1) (2027-01-01)


### Documentation

* lead the README with what Comitia does for you ([#84](https://github.com/ivanviragine/comitia/issues/84)) ([0332ed5](https://github.com/ivanviragine/comitia/commit/0332ed5df269f1d348b26bd36e188295967a5724))

## [2.8.0](https://github.com/ivanviragine/comitia/compare/v2.7.0...v2.8.0) (2027-01-01)


### Features

* check setup prerequisites for Comitia skills and browser sessions ([#82](https://github.com/ivanviragine/comitia/issues/82)) ([f201adf](https://github.com/ivanviragine/comitia/commit/f201adfe690c111a68bb5aaf2e3caaa3bb34138d))
* choose an icon for each participant ([#81](https://github.com/ivanviragine/comitia/issues/81)) ([8645da8](https://github.com/ivanviragine/comitia/commit/8645da85a6d5c7c50a9374044d48d6b5f86d8bb8))

## [2.7.0](https://github.com/ivanviragine/comitia/compare/v2.6.1...v2.7.0) (2027-01-01)


### Features

* **web:** chat with agents from the browser ([#80](https://github.com/ivanviragine/comitia/issues/80)) ([14ec462](https://github.com/ivanviragine/comitia/commit/14ec462b59f22e32326b234bae5f410e52ebc218))
* **web:** keep unfinished work and add undo for findings ([#78](https://github.com/ivanviragine/comitia/issues/78)) ([21eacd6](https://github.com/ivanviragine/comitia/commit/21eacd622c7a0b4b276952f5c6a818734862cd56))

## [2.6.1](https://github.com/ivanviragine/comitia/compare/v2.6.0...v2.6.1) (2027-01-01)


### Bug Fixes

* **ui:** disable Run now on read-only pages ([#76](https://github.com/ivanviragine/comitia/issues/76)) ([675f736](https://github.com/ivanviragine/comitia/commit/675f7361a91056bd0a90919e1997905d14236564))
* **ui:** let a recipe tab switch finish before saving ([675f736](https://github.com/ivanviragine/comitia/commit/675f7361a91056bd0a90919e1997905d14236564))

## [2.6.0](https://github.com/ivanviragine/comitia/compare/v2.5.0...v2.6.0) (2027-01-01)


### Features

* **ui:** put waiting runs first and make findings and requests readable ([#74](https://github.com/ivanviragine/comitia/issues/74)) ([b43bba1](https://github.com/ivanviragine/comitia/commit/b43bba1a51420f92e9f9b55acc9a826d921f522e))

## [2.5.0](https://github.com/ivanviragine/comitia/compare/v2.4.0...v2.5.0) (2026-12-31)


### Features

* run panels directly and resume unfinished reviews ([#71](https://github.com/ivanviragine/comitia/issues/71)) ([979c8da](https://github.com/ivanviragine/comitia/commit/979c8da3039fb8644cd6361cb3b816e6a958e82f))

## [2.4.0](https://github.com/ivanviragine/comitia/compare/v2.3.1...v2.4.0) (2026-12-29)


### Features

* preview setup, preserve edited skills and discover linked review reports ([#64](https://github.com/ivanviragine/comitia/issues/64)) ([4086078](https://github.com/ivanviragine/comitia/commit/40860786dd7490e2a77584978af4e2e827a9ad35))

## [2.3.1](https://github.com/ivanviragine/comitia/compare/v2.3.0...v2.3.1) (2026-12-29)


### Bug Fixes

* keep the browser responsive when recipe discovery stalls ([#62](https://github.com/ivanviragine/comitia/issues/62)) ([35d6994](https://github.com/ivanviragine/comitia/commit/35d6994b9bab524d45dddb0283af516105a016cf))

## [2.3.0](https://github.com/ivanviragine/comitia/compare/v2.2.0...v2.3.0) (2026-12-29)


### Features

* **stats:** label provider costs in panel reports with Crossby 0.95.0 ([#60](https://github.com/ivanviragine/comitia/issues/60)) ([25f1657](https://github.com/ivanviragine/comitia/commit/25f1657ce1adf78adf105a50d9c4a1a27956dbef))

## [2.2.0](https://github.com/ivanviragine/comitia/compare/v2.1.0...v2.2.0) (2026-12-29)


### Features

* **stats:** link panel costs to decisions, agreement and rechecks ([#57](https://github.com/ivanviragine/comitia/issues/57)) ([5e4a730](https://github.com/ivanviragine/comitia/commit/5e4a730caba76663c2c490d75b238fc1728c5ab5))


### Dependencies

* Require [Crossby 0.94.0](https://pypi.org/project/crossby/0.94.0/) for usage insights and subscription cost estimates ([#59](https://github.com/ivanviragine/comitia/pull/59)).

## [2.1.0](https://github.com/ivanviragine/comitia/compare/v2.0.0...v2.1.0) (2026-12-28)


### Features

* support quota-aware Claude models for isolated synthesizers and Delphi respondents ([#55](https://github.com/ivanviragine/comitia/issues/55)) ([4fbf9b2](https://github.com/ivanviragine/comitia/commit/4fbf9b2ffe0c9f4ea337f5b8fb9170e79302ddd2))

## [2.0.0](https://github.com/ivanviragine/comitia/compare/v0.8.0...v2.0.0) (2026-12-28)


### ⚠ BREAKING CHANGES

* See https://github.com/ivanviragine/comitia/blob/main/README.md#upgrading-from-0x

### Features

* unify human and AI recipes, panels and reports in Comitia v2 ([#53](https://github.com/ivanviragine/comitia/issues/53)) ([e0d5396](https://github.com/ivanviragine/comitia/commit/e0d5396707b0cdb792e7974a9411bdf9f5ded9c0))

## [0.8.0](https://github.com/ivanviragine/comitia/compare/v0.7.0...v0.8.0) (2026-12-22)


### Features

* **models:** use Claude 5.6 and GPT-6.2 Sol in PR reviews ([#31](https://github.com/ivanviragine/comitia/issues/31)) ([40524e5](https://github.com/ivanviragine/comitia/commit/40524e5835261d28bfa32ab6c74a06e943d6d8b4))

## [0.7.0](https://github.com/ivanviragine/comitia/compare/v0.6.0...v0.7.0) (2026-12-19)


### Features

* adopt Crossby 0.89.0 model catalogs ([#29](https://github.com/ivanviragine/comitia/issues/29)) ([08ff009](https://github.com/ivanviragine/comitia/commit/08ff00984d2cf523ec3ce38357cd5e80bbafaa38))

## [0.6.0](https://github.com/ivanviragine/comitia/compare/v0.5.0...v0.6.0) (2026-12-12)


### Features

* **starters:** adopt Crossby 0.87 and move Gemini participants to Gemini 4 Carbon ([#26](https://github.com/ivanviragine/comitia/issues/26)) ([755a1ee](https://github.com/ivanviragine/comitia/commit/755a1ee5a2485c19b575d4401b12b06d73377ffa))


### Bug Fixes

* **starters:** replace Gemini 4 Argon before its shutdown ([#24](https://github.com/ivanviragine/comitia/issues/24)) ([9f2a505](https://github.com/ivanviragine/comitia/commit/9f2a505c40d6fe87f8f93e6f0e830a66f91a78e0))

## [0.5.0](https://github.com/ivanviragine/comitia/compare/v0.4.2...v0.5.0) (2026-12-07)


### Features

* **panel:** preview shared quota and record provider usage ([#22](https://github.com/ivanviragine/comitia/issues/22)) ([fcae562](https://github.com/ivanviragine/comitia/commit/fcae5623e99255a2965c4253a583fd03dfd319b0))

## [0.4.2](https://github.com/ivanviragine/comitia/compare/v0.4.1...v0.4.2) (2026-12-06)


### Bug Fixes

* **ci:** allow five minutes for PyPI propagation ([#19](https://github.com/ivanviragine/comitia/issues/19)) ([8502d55](https://github.com/ivanviragine/comitia/commit/8502d556dbf933f611f5779ffe883500be3aacc0))

## [0.4.1](https://github.com/ivanviragine/comitia/compare/v0.4.0...v0.4.1) (2026-12-06)


### Bug Fixes

* **ci:** automate reviewed batch releases ([#16](https://github.com/ivanviragine/comitia/issues/16)) ([aba1573](https://github.com/ivanviragine/comitia/commit/aba15738680156df05a4252a2cf3bbbcfec07dcf))

## [0.4.0]

Earlier release notes: https://github.com/ivanviragine/comitia/releases/tag/v0.4.0
