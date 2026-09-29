# Susquehanna ↔ Kalshi ↔ Polymarket market map

**Research snapshot:** 2026-09-28  
**Scope:** 237 Susquehanna party contracts, representing 117 distinct election races/control questions.

## Executive finding

I found direct party-level contracts on both external venues for **224 of 237 Susquehanna contracts**, with complete direct coverage for **109 of 117 races** when the two chamber-control questions are included. The remaining exceptions are not naming failures: they are genuine product-shape or legal-definition differences.

The safe implementation conclusion is narrower than “same title = same market.” Use the direct matches as provisional reference feeds, but require a versioned rule checksum before enabling trading. Exclude all synthetic/candidate-only/named-independent mappings from automatic fair-value calculations until a dedicated transformation and basis-risk model exists.

## Coverage

| Measure | Result |
|---|---:|
| Susquehanna party contracts | 237 |
| Distinct Susquehanna races/control questions | 117 |
| Direct party contract on both Kalshi and Polymarket | 224 |
| Races eligible after rule checksum | 107 |
| Chamber-control races requiring manual definition review | 2 |
| Races with mixed status (D/R eligible; Independent excluded) | 3 |
| Races fully excluded from automatic baseline | 5 |

Kalshi contract statuses: direct=228, named_candidate_only=3, synthetic_candidate_basket=2, synthetic_combo=4.  
Polymarket contract statuses: candidate_only_event=6, direct=231.

## Grading standard

- **A-** — same election, same party outcome, and a direct binary external leg. The minus is deliberate: Susquehanna's standardized Election Outcome pages expose party/date metadata but not a full public resolution-source clause, while the external venues do.
- **B** — direct market, but rare control/tie/no-majority/caucus timing rules could produce a different legal result. This applies to U.S. House and Senate control.
- **C** — nearest event exists, but the mapping requires a combo marginal, a candidate basket, or substitutes a named independent for a generic Independent Party outcome. It is not a fungible reference contract.
- **N/A** — no reliable same-event mapping. None remained after the full audit, but the category is retained in the registry for future refreshes.

## Exceptions that must not feed the bot automatically

| Race | Venue issue | Why it matters |
|---|---|---|
| Alaska Governor | Kalshi and Polymarket are candidate-specific | A candidate basket can become incomplete after additions, withdrawals, replacement nominees, or party-label changes. |
| Alaska Senate | Polymarket is candidate-specific | No direct Democratic/Republican party leg was found. |
| California Governor | Polymarket is candidate-specific | No direct Democratic/Republican party leg was found. |
| Kansas Governor | Kalshi only has Governor–Senate combo legs | Summing two legs assumes the Senate winner is one of the two major parties and adds execution risk. |
| New Hampshire Governor | Kalshi only has Governor–Senate combo legs | Same synthetic-marginal problem as Kansas. |
| Montana Senate — Independent | Kalshi names Seth Bodnar | Susquehanna and Polymarket are generic independent-winner propositions. |
| Nebraska Senate — Independent | Kalshi names Dan Osborn | A different independent winner would break equivalence. |
| Rhode Island Governor — Independent | Kalshi names Ken Block | A different independent winner would break equivalence. |

## Resolution-basis findings

1. **Susquehanna timing is the largest unresolved item.** The pages show a November 4, 2026 settlement date for these election contracts—one day after Election Day—while Kalshi generally defines the outcome through who is sworn in/inaugurated and Polymarket frequently falls back to official certification. Treat the Susquehanna date as a material ambiguity, especially for recounts, litigation, and runoffs.
2. **House/Senate control is not a plain election-winner question.** Polymarket publishes explicit majority, Speaker, Vice President, independent-caucus, vacancy, and runoff logic. Kalshi also has fallback timing tied to chamber organization. Susquehanna's short freeform text does not expose the same detail.
3. **Party identity can diverge.** Polymarket generally keys party outcomes to nomination/ballot affiliation; Kalshi often keys them to the affiliation of the person ultimately sworn in. Susquehanna exposes only `Party Winner` in the structured metadata for standard election markets.
4. **A price feed is not a contract-equivalence proof.** The bot should store the rule text/hash, event identifiers, and mapping grade alongside every observation. Disable a mapping automatically if an external venue changes the title, party leg, resolution source, or rules hash.

## Recommended production allow-list

Enable only rows marked `eligible_after_rule_checksum`, and only after:

- retrieving fresh rules from all three venues at startup and periodically thereafter;
- requiring exactly one direct party leg on each external venue;
- confirming the election date, office/district, party, and runoff treatment;
- applying a basis-risk buffer in addition to fees, spread, slippage, and latency;
- disabling the mapping on any identifier/rule mutation; and
- manually approving chamber-control contracts and every C-grade exception.

## Full race-level map

The table is compact by design. `D`, `R`, and `I` identify party legs; external entries are tradable market IDs. If an entry says “no direct party leg,” the linked event is only the nearest same-election product. Full titles, URLs, formulas, and notes are in the CSV/JSON files.

| Susquehanna race | SUSQ IDs | Parties | Kalshi market ticker(s) | Polymarket market ID(s) | Grade | Bot action |
|---|---:|---|---|---|---|---|
| AL-02 House race | 318, 319 | D/R | D:KXHOUSERACE-AL02-26-D; R:KXHOUSERACE-AL02-26-R | D:1280801; R:1280800 | A- | eligible after rule checksum |
| AZ-01 House race | 197, 198 | D/R | D:HOUSEAZ1-26-D; R:HOUSEAZ1-26-R | D:942084; R:942082 | A- | eligible after rule checksum |
| AZ-06 House race | 199, 200 | D/R | D:HOUSEAZ6-26-D; R:HOUSEAZ6-26-R | D:942162; R:942159 | A- | eligible after rule checksum |
| Alabama Governor | 155, 156 | D/R | D:GOVPARTYAL-26-D; R:GOVPARTYAL-26-R | D:629270; R:629271 | A- | eligible after rule checksum |
| Alabama Senate | 252, 253 | D/R | D:SENATEAL-26-D; R:SENATEAL-26-R | D:630627; R:630628 | A- | eligible after rule checksum |
| Alaska Governor | 368, 369 | D/R | D:KXGOVAK-26-TBEG, KXGOVAK-26-MPEL, KXGOVAK-26-MCLA, KXGOVAK-26-JKRE; R:KXGOVAK-26-CBIS, KXGOVAK-26-NDAH, KXGOVAK-26-EDEV, KXGOVAK-26-BWIL, KXGOVAK-26-DBRO, KXGOVAK-26-SHUG, KXGOVAK-26-MHEI, KXGOVAK-26-ACRU, KXGOVAK-26-TTAY, KXGOVAK-26-LMUR, KXGOVAK-26-LCMG | D:59234 (no direct party leg); R:59234 (no direct party leg) | C | exclude automatic baseline |
| Alaska Senate | 377, 378 | D/R | D:SENATEAK-26-D; R:SENATEAK-26-R | D:59233 (no direct party leg); R:59233 (no direct party leg) | C | exclude automatic baseline |
| Arizona Governor | 159, 160 | D/R | D:GOVPARTYAZ-26-D; R:GOVPARTYAZ-26-R | D:629183; R:629184 | A- | eligible after rule checksum |
| Arkansas Governor | 157, 158 | D/R | D:GOVPARTYAR-26-D; R:GOVPARTYAR-26-R | D:629283; R:629284 | A- | eligible after rule checksum |
| Arkansas Senate | 254, 255 | D/R | D:SENATEAR-26-D; R:SENATEAR-26-R | D:630653; R:630654 | A- | eligible after rule checksum |
| CA-22 House race | 201, 202 | D/R | D:HOUSECA22-26-D; R:HOUSECA22-26-R | D:703686; R:703685 | A- | eligible after rule checksum |
| CA-48 House race | 203, 204 | D/R | D:KXHOUSERACE-CA48-26-D; R:KXHOUSERACE-CA48-26-R | D:1282825; R:1282824 | A- | eligible after rule checksum |
| CO-03 House race | 205, 206 | D/R | D:HOUSECO3-26-D; R:HOUSECO3-26-R | D:942304; R:942301 | A- | eligible after rule checksum |
| CO-04 House race | 207, 208 | D/R | D:KXHOUSERACE-CO04-26-D; R:KXHOUSERACE-CO04-26-R | D:1282881; R:1282880 | A- | eligible after rule checksum |
| CO-08 House race | 209, 210 | D/R | D:HOUSECO8-26-D; R:HOUSECO8-26-R | D:942325; R:942324 | A- | eligible after rule checksum |
| California Governor | 161, 162 | D/R | D:GOVPARTYCA-26-D; R:GOVPARTYCA-26-R | D:57096 (no direct party leg); R:57096 (no direct party leg) | C | exclude automatic baseline |
| Colorado Governor | 163, 164 | D/R | D:GOVPARTYCO-26-D; R:GOVPARTYCO-26-R | D:629296; R:629297 | A- | eligible after rule checksum |
| Colorado Senate | 256, 257 | D/R | D:SENATECO-26-D; R:SENATECO-26-R | D:630666; R:630667 | A- | eligible after rule checksum |
| Connecticut Governor | 298, 165 | D/R | D:GOVPARTYCT-26-D; R:GOVPARTYCT-26-R | D:629311; R:629312 | A- | eligible after rule checksum |
| Delaware Senate | 353, 386 | D/R | D:SENATEDE-26-D; R:SENATEDE-26-R | D:630679; R:630680 | A- | eligible after rule checksum |
| FL-07 House race | 320, 321 | D/R | D:KXHOUSERACE-FL07-26-D; R:KXHOUSERACE-FL07-26-R | D:1283001; R:1283000 | A- | eligible after rule checksum |
| FL-09 House race | 211, 322 | D/R | D:KXHOUSERACE-FL09-26-D; R:KXHOUSERACE-FL09-26-R | D:1283017; R:1283016 | A- | eligible after rule checksum |
| FL-13 House race | 323, 212 | D/R | D:HOUSEFL13-26-D; R:HOUSEFL13-26-R | D:942401; R:942400 | A- | eligible after rule checksum |
| FL-16 House race | 324, 325 | D/R | D:KXHOUSERACE-FL16-26-D; R:KXHOUSERACE-FL16-26-R | D:1283065; R:1283064 | A- | eligible after rule checksum |
| FL-20 House race | 326, 327 | D/R | D:KXHOUSERACE-FL20-26-D; R:KXHOUSERACE-FL20-26-R | D:1283097; R:1283096 | A- | eligible after rule checksum |
| FL-22 House race | 328, 329 | D/R | D:KXHOUSERACE-FL22-26-D; R:KXHOUSERACE-FL22-26-R | D:1283113; R:1283112 | A- | eligible after rule checksum |
| Florida Governor | 299, 300 | D/R | D:GOVPARTYFL-26-D; R:GOVPARTYFL-26-R | D:629324; R:629325 | A- | eligible after rule checksum |
| Florida Senate | 354, 355 | D/R | D:SENATEFLS-26-D; R:SENATEFLS-26-R | D:631044; R:631045 | A- | eligible after rule checksum |
| Georgia Governor | 166, 167 | D/R | D:GOVPARTYGA-26-D; R:GOVPARTYGA-26-R | D:629337; R:629338 | A- | eligible after rule checksum |
| Georgia Senate | 258, 259 | D/R | D:SENATEGA-26-D; R:SENATEGA-26-R | D:630692; R:630693 | A- | eligible after rule checksum |
| Hawaii Governor | 301, 302 | D/R | D:GOVPARTYHI-26-D; R:GOVPARTYHI-26-R | D:629350; R:629351 | A- | eligible after rule checksum |
| IA-01 House race | 213, 214 | D/R | D:HOUSEIA1-26-D; R:HOUSEIA1-26-R | D:942433; R:942432 | A- | eligible after rule checksum |
| IA-02 House race | 215, 216 | D/R | D:KXHOUSERACE-IA02-26-D; R:KXHOUSERACE-IA02-26-R | D:1283289; R:1283288 | A- | eligible after rule checksum |
| IA-03 House race | 217, 218 | D/R | D:HOUSEIA3-26-D; R:HOUSEIA3-26-R | D:942445; R:942444 | A- | eligible after rule checksum |
| Idaho Governor | 170, 171 | D/R | D:GOVPARTYID-26-D; R:GOVPARTYID-26-R | D:629363; R:629364 | A- | eligible after rule checksum |
| Idaho Senate | 262, 263 | D/R | D:SENATEID-26-D; R:SENATEID-26-R | D:630705; R:630706 | A- | eligible after rule checksum |
| Illinois Governor | 172, 173 | D/R | D:GOVPARTYIL-26-D; R:GOVPARTYIL-26-R | D:629376; R:629377 | A- | eligible after rule checksum |
| Illinois Senate | 264, 265 | D/R | D:SENATEIL-26-D; R:SENATEIL-26-R | D:630720; R:630721 | A- | eligible after rule checksum |
| Iowa Governor | 168, 169 | D/R | D:GOVPARTYIA-26-D; R:GOVPARTYIA-26-R | D:629397; R:629398 | A- | eligible after rule checksum |
| Iowa Senate | 260, 261 | D/R | D:SENATEIA-26-D; R:SENATEIA-26-R | D:630733; R:630734 | A- | eligible after rule checksum |
| KY-04 House race | 219, 220 | D/R | D:KXHOUSERACE-KY04-26-D; R:KXHOUSERACE-KY04-26-R | D:1283569; R:1283568 | A- | eligible after rule checksum |
| Kansas Governor | 303, 304 | D/R | D:KXKSSENGOVCOMBO-26NOV-DEMDEM, KXKSSENGOVCOMBO-26NOV-DEMREP; R:KXKSSENGOVCOMBO-26NOV-REPDEM, KXKSSENGOVCOMBO-26NOV-REPREP | D:629412; R:629413 | C | exclude automatic baseline |
| Kansas Senate | 356, 357 | D/R | D:SENATEKS-26-D; R:SENATEKS-26-R | D:630746; R:630747 | A- | eligible after rule checksum |
| Kentucky Senate | 266, 267 | D/R | D:SENATELA-26-D; R:SENATELA-26-R | D:630759; R:630760 | A- | eligible after rule checksum |
| Louisiana Senate | 268, 269 | D/R | D:KXSENATELA-26NOV-D; R:KXSENATELA-26NOV-R | D:634878; R:634879 | A- | eligible after rule checksum |
| ME-02 House race | 221, 222 | D/R | D:HOUSEME2-26-D; R:HOUSEME2-26-R | D:3006483; R:3006482 | A- | eligible after rule checksum |
| MI-07 House race | 330, 331 | D/R | D:HOUSEMI7-26-D; R:HOUSEMI7-26-R | D:942722; R:942721 | A- | eligible after rule checksum |
| MI-10 House race | 332, 333 | D/R | D:HOUSEMI10-26-D; R:HOUSEMI10-26-R | D:942776; R:942774 | A- | eligible after rule checksum |
| MN-01 House race | 334, 335 | D/R | D:KXHOUSERACE-MN01-26-D; R:KXHOUSERACE-MN01-26-R | D:1283849; R:1283848 | A- | eligible after rule checksum |
| MN-02 House race | 336, 337 | D/R | D:HOUSEMN2-26-D; R:HOUSEMN2-26-R | D:942820; R:942819 | A- | eligible after rule checksum |
| MN-05 House race | 338, 339 | D/R | D:KXHOUSERACE-MN05-26-D; R:KXHOUSERACE-MN05-26-R | D:1283873; R:1283872 | A- | eligible after rule checksum |
| MT-01 House race | 223, 224 | D/R | D:HOUSEMT1-26-D; R:HOUSEMT1-26-R | D:942843; R:942841 | A- | eligible after rule checksum |
| Maine Governor | 176, 177 | D/R | D:GOVPARTYME-26-D; R:GOVPARTYME-26-R | D:629425; R:629426 | A- | eligible after rule checksum |
| Maine Senate | 270, 271 | D/R | D:SENATEME-26-D; R:SENATEME-26-R | D:630772; R:630773 | A- | eligible after rule checksum |
| Maryland Governor | 174, 175 | D/R | D:GOVPARTYMD-26-D; R:GOVPARTYMD-26-R | D:629438; R:629439 | A- | eligible after rule checksum |
| Massachusetts Governor | 370, 371 | D/R | D:GOVPARTYMA-26-D; R:GOVPARTYMA-26-R | D:629451; R:629452 | A- | eligible after rule checksum |
| Massachusetts Senate | 379, 380 | D/R | D:SENATEMA-26-D; R:SENATEMA-26-R | D:630790; R:630791 | A- | eligible after rule checksum |
| Michigan Governor | 305, 306 | D/R | D:GOVPARTYMI-26-D; R:GOVPARTYMI-26-R | D:629464; R:629465 | A- | eligible after rule checksum |
| Michigan Senate | 358, 359 | D/R | D:SENATEMI-26-D; R:SENATEMI-26-R | D:630805; R:630806 | A- | eligible after rule checksum |
| Minnesota Governor | 307, 308 | D/R | D:GOVPARTYMN-26-D; R:GOVPARTYMN-26-R | D:629477; R:629478 | A- | eligible after rule checksum |
| Minnesota Senate | 360, 361 | D/R | D:SENATEMN-26-D; R:SENATEMN-26-R | D:630818; R:630819 | A- | eligible after rule checksum |
| Mississippi Senate | 272, 273 | D/R | D:SENATEMS-26-D; R:SENATEMS-26-R | D:631017; R:631018 | A- | eligible after rule checksum |
| Montana Senate | 274, 275, 276 | D/R/I | D:SENATEMT-26-D; R:SENATEMT-26-R; I:SENATEMT-26-IND | D:630831; R:630832; I:630833 | C | mixed: D/R eligible; I excluded |
| NE-02 House race | 225, 226 | D/R | D:HOUSENE2-26-D; R:HOUSENE2-26-R | D:942878; R:942877 | A- | eligible after rule checksum |
| NH-01 House race | 375, 376 | D/R | D:HOUSENH1-26-D; R:HOUSENH1-26-R | D:942910; R:942909 | A- | eligible after rule checksum |
| NJ-07 House race | 227, 228 | D/R | D:HOUSENJ7-26-D; R:HOUSENJ7-26-R | D:942979; R:942978 | A- | eligible after rule checksum |
| NY-13 House race | 229, 230 | D/R | D:KXHOUSERACE-NY13-26-D; R:KXHOUSERACE-NY13-26-R | D:1284299; R:1284298 | A- | eligible after rule checksum |
| NY-17 House race | 231, 232 | D/R | D:HOUSENY17-26-D; R:HOUSENY17-26-R | D:943441; R:943440 | A- | eligible after rule checksum |
| Nebraska Governor | 178, 179 | D/R | D:GOVPARTYNE-26-D; R:GOVPARTYNE-26-R | D:629490; R:629491 | A- | eligible after rule checksum |
| Nebraska Senate | 279, 281, 280 | D/R/I | D:SENATENE-26-D; R:SENATENE-26-R; I:SENATENE-26-DOSB | D:634891; R:634892; I:634893 | C | mixed: D/R eligible; I excluded |
| Nevada Governor | 182, 183 | D/R | D:GOVPARTYNV-26-D; R:GOVPARTYNV-26-R | D:629505; R:629506 | A- | eligible after rule checksum |
| New Hampshire Governor | 372, 373 | D/R | D:KXNHSENGOVCOMBO-26NOV-DEMDEM, KXNHSENGOVCOMBO-26NOV-DEMREP; R:KXNHSENGOVCOMBO-26NOV-REPDEM, KXNHSENGOVCOMBO-26NOV-REPREP | D:629518; R:629519 | C | exclude automatic baseline |
| New Hampshire Senate | 381, 382 | D/R | D:SENATENH-26-D; R:SENATENH-26-R | D:630844; R:630845 | A- | eligible after rule checksum |
| New Jersey Senate | 282, 283 | D/R | D:SENATENJ-26-D; R:SENATENJ-26-R | D:630857; R:630858 | A- | eligible after rule checksum |
| New Mexico Governor | 180, 181 | D/R | D:GOVPARTYNM-26-D; R:GOVPARTYNM-26-R | D:629531; R:629532 | A- | eligible after rule checksum |
| New Mexico Senate | 284, 285 | D/R | D:SENATENM-26-D; R:SENATENM-26-R | D:630870; R:630871 | A- | eligible after rule checksum |
| New York Governor | 184, 185 | D/R | D:GOVPARTYNY-26-D; R:GOVPARTYNY-26-R | D:629544; R:629545 | A- | eligible after rule checksum |
| North Carolina Senate | 277, 278 | D/R | D:SENATENC-26-D; R:SENATENC-26-R | D:630883; R:630884 | A- | eligible after rule checksum |
| Oklahoma Governor | 186, 374 | D/R | D:GOVPARTYOK-26-D; R:GOVPARTYOK-26-R | D:629570; R:629571 | A- | eligible after rule checksum |
| Oklahoma Senate | 383, 286 | D/R | D:SENATEOK-26-D; R:SENATEOK-26-R | D:631030; R:631031 | A- | eligible after rule checksum |
| Oregon Governor | 187, 188 | D/R | D:GOVPARTYOR-26-D; R:GOVPARTYOR-26-R | D:629583; R:629584 | A- | eligible after rule checksum |
| Oregon Senate | 287, 288 | D/R | D:SENATEOR-26-D; R:SENATEOR-26-R | D:630898; R:630899 | A- | eligible after rule checksum |
| PA-01 House race | 233, 234 | D/R | D:HOUSEPA1-26-D; R:HOUSEPA1-26-R | D:943749; R:943748 | A- | eligible after rule checksum |
| PA-07 House race | 235, 236 | D/R | D:HOUSEPA7-26-D; R:HOUSEPA7-26-R | D:943797; R:943796 | A- | eligible after rule checksum |
| PA-08 House race | 237, 238 | D/R | D:HOUSEPA8-26-D; R:HOUSEPA8-26-R | D:943943; R:943942 | A- | eligible after rule checksum |
| PA-10 House race | 239, 240 | D/R | D:HOUSEPA10-26-D; R:HOUSEPA10-26-R | D:943955; R:943954 | A- | eligible after rule checksum |
| Pennsylvania Governor | 189, 190 | D/R | D:GOVPARTYPA-26-D; R:GOVPARTYPA-26-R | D:629614; R:629615 | A- | eligible after rule checksum |
| Rhode Island Governor | 384, 385, 191 | D/R/I | D:GOVPARTYRI-26-D; R:GOVPARTYRI-26-R; I:GOVPARTYRI-26-KBLO | D:629627; R:629628; I:629629 | C | mixed: D/R eligible; I excluded |
| Rhode Island Senate | 387, 388 | D/R | D:SENATERI-26-D; R:SENATERI-26-R | D:630911; R:630912 | A- | eligible after rule checksum |
| SC-01 House race | 241, 242 | D/R | D:KXHOUSERACE-SC01-26-D; R:KXHOUSERACE-SC01-26-R | D:1284672; R:1284671 | A- | eligible after rule checksum |
| South Carolina Governor | 192, 193 | D/R | D:GOVPARTYSC-26-D; R:GOVPARTYSC-26-R | D:629640; R:629641 | A- | eligible after rule checksum |
| South Carolina Senate | 289, 290 | D/R | D:SENATESC-26-D; R:SENATESC-26-R | D:630924; R:630925 | A- | eligible after rule checksum |
| South Dakota Governor | 194, 309 | D/R | D:GOVPARTYSD-26-D; R:GOVPARTYSD-26-R | D:629653; R:629654 | A- | eligible after rule checksum |
| South Dakota Senate | 291, 292 | D/R | D:SENATESD-26-D; R:SENATESD-26-R | D:630937; R:630938 | A- | eligible after rule checksum |
| TN-05 House race | 340, 341 | D/R | D:KXHOUSERACE-TN05-26-D; R:KXHOUSERACE-TN05-26-R | D:1284768; R:1284767 | A- | eligible after rule checksum |
| TX-15 House race | 243, 244 | D/R | D:HOUSETX15-26-D; R:HOUSETX15-26-R | D:944201; R:944199 | A- | eligible after rule checksum |
| TX-23 House race | 245, 246 | D/R | D:KXHOUSERACE-TX23-26-D; R:KXHOUSERACE-TX23-26-R | D:1284960; R:1284959 | A- | eligible after rule checksum |
| TX-28 House race | 247, 248 | D/R | D:HOUSETX28-26-D; R:HOUSETX28-26-R | D:944222; R:944221 | A- | eligible after rule checksum |
| Tennessee Governor | 310, 311 | D/R | D:GOVPARTYTN-26-D; R:GOVPARTYTN-26-R | D:629666; R:629667 | A- | eligible after rule checksum |
| Tennessee Senate | 362, 363 | D/R | D:SENATETN-26-D; R:SENATETN-26-R | D:630950; R:630951 | A- | eligible after rule checksum |
| Texas Governor | 195, 196 | D/R | D:GOVPARTYTX-26-D; R:GOVPARTYTX-26-R | D:629690; R:629691 | A- | eligible after rule checksum |
| Texas Senate | 293, 294 | D/R | D:SENATETX-26-D; R:SENATETX-26-R | D:630963; R:630964 | A- | eligible after rule checksum |
| U.S. House | 151, 152 | D/R | D:CONTROLH-2026-D; R:CONTROLH-2026-R | D:562802; R:562803 | B | manual review: control definition |
| U.S. Senate | 153, 154 | D/R | D:CONTROLS-2026-D; R:CONTROLS-2026-R | D:562793; R:562794 | B | manual review: control definition |
| VA-01 House race | 342, 249 | D/R | D:HOUSEVA1-26-D; R:HOUSEVA1-26-R | D:944282; R:944281 | A- | eligible after rule checksum |
| VA-02 House race | 343, 250 | D/R | D:HOUSEVA2-26-D; R:HOUSEVA2-26-R | D:944290; R:944289 | A- | eligible after rule checksum |
| VA-05 House race | 344, 345 | D/R | D:KXHOUSERACE-VA05-26-D; R:KXHOUSERACE-VA05-26-R | D:1285080; R:1285079 | A- | eligible after rule checksum |
| VA-07 House race | 251, 346 | D/R | D:HOUSEVA7-26-D; R:HOUSEVA7-26-R | D:944298; R:944297 | A- | eligible after rule checksum |
| Vermont Governor | 312, 313 | D/R | D:GOVPARTYVT-26-D; R:GOVPARTYVT-26-R | D:629707; R:629708 | A- | eligible after rule checksum |
| Virginia Senate | 295, 364 | D/R | D:SENATEVA-26-D; R:SENATEVA-26-R | D:630976; R:630977 | A- | eligible after rule checksum |
| WA-03 House race | 347, 348 | D/R | D:HOUSEWA3-26-D; R:HOUSEWA3-26-R | D:944314; R:944313 | A- | eligible after rule checksum |
| WI-01 House race | 349, 350 | D/R | D:HOUSEWI1-26-D; R:HOUSEWI1-26-R | D:944334; R:944333 | A- | eligible after rule checksum |
| WI-03 House race | 351, 352 | D/R | D:HOUSEWI3-26-D; R:HOUSEWI3-26-R | D:944342; R:944341 | A- | eligible after rule checksum |
| West Virginia Senate | 296, 297 | D/R | D:SENATEWV-26-D; R:SENATEWV-26-R | D:630989; R:630990 | A- | eligible after rule checksum |
| Wisconsin Governor | 314, 315 | D/R | D:GOVPARTYWI-26-D; R:GOVPARTYWI-26-R | D:629720; R:629721 | A- | eligible after rule checksum |
| Wyoming Governor | 316, 317 | D/R | D:GOVPARTYWY-26-D; R:GOVPARTYWY-26-R | D:629733; R:629734 | A- | eligible after rule checksum |
| Wyoming Senate | 365, 366 | D/R | D:SENATEWY-26-D; R:SENATEWY-26-R | D:631002; R:631003 | A- | eligible after rule checksum |

## Method

1. Enumerated the live Susquehanna tournament catalog and deduplicated party contracts into underlying races.
2. Pulled all open 2026 election events from Kalshi's official Events API and Polymarket's official Gamma Events API.
3. Matched deterministic office/state/district titles, then verified the individual party leg and inspected resolution text. Fuzzy candidates were used only for discovery, never for final approval.
4. Classified direct, synthetic, named-candidate-only, and candidate-only-event mappings; then validated counts and identifier uniqueness in code.

## Primary sources

- [Susquehanna competition marketplace](https://sig.thesuper.market/markets?tournament=midterm-elections)
- [Susquehanna API documentation](https://sig.thesuper.market/api/v1/docs)
- [Kalshi Get Events documentation](https://docs.kalshi.com/api-reference/events/get-events)
- [Kalshi Get Event documentation](https://docs.kalshi.com/api-reference/events/get-event)
- [Polymarket market-discovery documentation](https://docs.polymarket.com/market-data/discover-markets)
- [Polymarket Gamma Events API](https://gamma-api.polymarket.com/events)

## Deliverable notes

The CSV is the easiest review surface. The JSON registry is the bot-oriented source of truth and preserves nested market identifiers, formulas, and warnings. This is a point-in-time research snapshot; event rosters and rules can change before trading begins.
