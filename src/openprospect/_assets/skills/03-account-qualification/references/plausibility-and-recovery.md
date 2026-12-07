# Plausibility guards, meaning judgment, and offline recovery

This reference details the deterministic sizing guards and zero-discovery recovery passes used by `03-account-qualification`.

## Deterministic plausibility rules for sizing metrics

Naive regular expressions routinely extract years, postal codes, review counts, street numbers, and listing IDs as fleet or facility counts. Apply these rules in code before passing a candidate snippet to `JudgePort`:

| Trap | Example false positive | Required guard |
| --- | --- | --- |
| Years and postal codes | `Since 1998 serving facilities`, `Toledo OH 43604` | Reject bare 4-digit numbers in `1900..2099` and 5-digit numbers near state codes or address labels |
| Attached alphanumeric tokens | `unit624`, `624home`, `bay#402` | Reject digits directly touching letters or `#` / `ID` prefixes |
| Distant noun span | `500 reviews ... we manage locations` | Require the number and a `sizing_metric.nouns` token within 2 words |
| Contact and commercial furniture | `1,200 reviews`, `$450 per unit`, `2 million square feet` | Reject matches inside windows containing `tel`, `phone`, `fax`, `zip`, `postcode`, `price`, `$`, `reviews`, `stars`, `million`, `billion`, `sq ft` |
| Implausible magnitude | `98,420 active bays` for a regional shop | Enforce `sizing_metric.max_plausible` from `icp_contract.yaml`; send out-of-range figures to `held` |
| Conflicting figures | Homepage says `35+`, about page says `28` | Pick the conservative lower figure (`28`), record the conflict in `notes`, and lower confidence when variance exceeds 25% |

## Counted floors from individual listing URLs

When a site lists its facilities, vehicles, properties, or locations individually without stating a total:

1. Collect links from the domain's banked index pages.
2. Keep only links on the **same registrable host**.
3. Require a shallow, repeatable path structure with an item-specific tail (numeric ID or multi-word slug such as `/locations/toledo-cold-hub` or `/fleet/unit-408`).
4. Exclude pagination links (`?page=2`), category filters, tag pages, blog posts, and sitemap totals. A sitemap count is not an inventory count.
5. Record the deduplicated link count in `estimated_value` with `method: "estimated"`, state the exact URL pattern in `notes`, and cap confidence at `0.55`.

## Meaning judgment (`JudgePort`)

Regex detects that a number sits next to an inventory noun; it cannot tell whether that number counts the company's own book or refers to a trade-association statistic, regional census, or customer capacity.

Pass a window of 250 to 400 characters surrounding each surviving regex match to `JudgePort.judge_batch` with one binary `QuestionSpec`:

- `name`: `owns_counted_inventory`
- `kind`: `binary`
- `true` criterion: The text states that this specific company currently operates, owns, or manages this exact count of items matching `sizing_metric.nouns`.
- `false` criterion: The number is a street address, listing ID, regional census, industry statistic, review count, fee, historical founding year, maximum capacity of a third-party venue, or software vendor's aggregate customer total.

Accept the stated count only when `probability >= 0.80`. Never ask `JudgePort` to compute, sum, or guess a number.

## Offline recovery workflow

Run two offline recovery passes whenever qualified volume lags `target_count` before allocating fresh search budget:

1. **Reject re-judgment pass (0 fetches).** Pull domains rejected by earlier heuristic or keyword filters whose pages already sit in `PageBank`. Run the `JudgePort` business-model questions on retained text. Re-admit genuine operators without re-applying the brittle regex that dropped them.
2. **Missing-index link pass (targeted fetches only).** For confirmed operators whose status is `held` solely due to unknown sizing, inspect `RetainedPage.links` on their banked homepage for high-signal index paths (`locations`, `facilities`, `fleet`, `properties`, `units`, `branches`, `equipment`, `catalog`). Fetch only the top 1 to 2 matching same-host URLs, bank them, and re-run deterministic extraction across all banked pages for that domain.
