# CIHI workbook and data quality notes

## Finding long-term care homes

Open [the long-term care home workbook](../data/cihi_ltc_with_hl.xlsx) and select a province or territory. Use **Place or organization** to find a home. The Overview tab gives result counts and counts of distinct facility names.

The home workbook includes **75,850 rows** across **nine publicly reported home quality indicators**, for fiscal years **2020–2021 through 2024–2025**. It uses `Reporting level = Facility`, `Main metric = Yes`, and `Metric = Risk-adjusted rate`. This selects the home-level percentages. The workbook retains source fields including confidence intervals, performance comparisons, trends, and suppression labels. [CIHI Long-term care dashboard](https://www.cihi.ca/en/dashboards/long-term-care) · [Nine publicly reported home quality indicators](https://www.oltcc.ca/wp-content/uploads/2024/04/5-Ontarios_Long-Term_Care_COVID-19_Commission_Final_ReportAPRIL2021.pdf#page=98)

The nine indicators cover falls, worsening pressure ulcers, potentially inappropriate antipsychotic use, restraint use, improved physical functioning, worsened physical functioning, worsened depressive mood, pain, and worsened pain. Dashboard contextual measures, assessment denominators, and aggregate reporting levels fall outside the home workbook’s scope.

## Comparing the two workbooks

The [baseline workbook](../data/cihi_ltc_with_hl.xlsx) has 34 data columns. The [reduced workbook](../data/cihi_ltc_without_hl.xlsx) has 13. Both have the same 75,850 records, in the same sheet and row order, with identical values in the 13 shared columns.

The reduced workbook drops auxiliary columns with at least one blank, dash, `Not applicable`, `Not available`, `Suppressed`, or `Missing Value` entry. It retains `Province/territory` for grouping and `Metric value` for the result, including their original markers.

- Geography and facility context include Region, Corporation, Hospital peer group, and Long-Term Care Facility Size.
- Indicator segmentation includes Indicator segment, Segment value, Breakdowns, Breakdown value, and both the Level 2 and Level 3 breakdown fields and their value fields.
- Statistical and performance detail includes both confidence interval limits, Statistically different, Performance trend, Performance comparison, and Top results.
- Coverage and notes include Data coverage, Data notes, and Trend note.

Both workbooks can drive the same dashboard. The two instance commands and recording paths are in the [comparison instructions](../README.md#compare-the-ltc-datasets).

## Full CIHI export

The original local export at `data/cihi.csv` contains **1,734,089 data rows**, **34 source columns**, and **122 distinct indicator names**. It covers multiple health topics, including hospital care, organ transplants, and long-term care. The LTC comparison workbooks preserve source order within each tab and retain repeated records from the export.

The separate mediator and handoff demo uses the original CSV for national rates and source record numbers. The dashboard and agent CLI default to the baseline workbook and use [the bundled sample](../data/synthetic_rates.csv) when that workbook is absent.

## Coverage and data quality

- **Some facility records lack a province.** The Province unspecified tab contains 178 rows across nine facility names. The home workbook uses the province field as published. A home such as Southbridge Care Homes Inc. — Fosterbrooke (Ont.) can appear on both Ontario and Province unspecified when its rows have different published province values.
- **Facility coverage varies by jurisdiction.** The Northwest Territories, Nunavut, Prince Edward Island, and Quebec have zero home-level results for these nine indicators in the export. A count of zero indicates a gap in this view of the export.
- **Repeated rows are common.** The source contains 381,023 repeated rows beyond the first occurrence of each exact 34-field record, about 22% of all rows. Ontario alone has 102,036 such repetitions. For analysis, decide how to handle exact duplicates before counting or aggregating. Rows for the same facility and fiscal year can also differ by indicator, metric, or breakdown.
- **Missing results use several labels.** The home workbook contains 735 suppressed rates. Across the full export, `Metric value` contains 310,807 instances of `Suppressed`, 14,100 of `Not available`, 142 dashes, 58 of `Not applicable`, and 27 of `Missing Value`. These counts include source repetitions. Treat the labels as distinct from zero.
- **Metric values and periods vary in meaning.** The export mixes numeric results and categories such as `Urban` or `Large`. Check **Indicator**, **Metric**, and **Unit of measure** before aggregating. The export also mixes fiscal, calendar, and pooled periods. Check **Time scale** alongside **Time frame** before comparing results.
