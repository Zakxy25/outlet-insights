# Design notes

## The problem

A café owner has the data to answer everyday questions, but it sits in POS exports, hand-kept registers and review apps. The app must work on one laptop, without cloud services, and must be honest when it is unsure.

## Main decisions

| Decision | Why | Cost |
|---|---|---|
| Local model through Ollama | Sales data never leaves the laptop, and there is no running cost | Smaller models make more mistakes than cloud models |
| Model writes SQL, not answers | Numbers come from the database, and the owner can inspect the query | Questions that SQL cannot express are not supported |
| Few, flat tables with ready-made `hour`, `weekday` and `order_id` columns | Fewer joins and less date arithmetic means fewer model mistakes | Some repeated data |
| Separate files for demo and real data | Real figures cannot appear in an interview by accident | None worth noting |
| Simple blended forecast instead of Prophet | Installs anywhere, works with a few weeks of data, and can be explained | Does not learn yearly seasonality |

## Trusting model-written SQL

Safety (the query cannot do harm) has independent layers: a single-`SELECT` check, a read-only connection, a SQLite authorizer that allows only listed tables and functions, a 1,000-row cap and a 10-second limit. Tests bypass the first layer to prove that the others hold on their own.

Correctness (the query answers the right question) is harder, because a wrong query often runs without an error. Measured mistakes led to these checks:

- comparing a full last month with a partial this month;
- adding a date filter that nobody asked for;
- counting bill lines as orders.

When one is found, the model gets one chance to correct its query. If the doubt remains, the answer is shown with a warning. Every number in the written answer must also appear in the result table, otherwise a plain sentence built from the table is shown instead.

## Measured question accuracy

`scripts/evaluate_questions.py` compares the model's results with hand-written SQL on seeded demo data. Measured in December 2026 on an Apple M3 Pro:

| Model | First version, 16 questions | After improvement, same 16 | 14 held-out questions | Average time |
|---|---|---|---|---|
| qwen3:8b | 11 | 14 | **13** | 4.5 s |
| qwen2.5:7b | 8 | 13 | **11** | 4.1 s |

The prompt was improved using the first 16 questions, so quote the held-out column. Scoring also became slightly different after the first run: it now checks more values, and accepts one row with a column per group. With only 14 questions, one question is 7 percentage points, so treat this as an indication and not a precise rate. Real data will have messier item names.

If the held-out questions are ever used to change the prompt, write new ones.

## Reading files nobody planned for

Name rules recognise common headings instantly. Only when they cannot place a required column does the model see the first rows and propose what each column means.

The proposal is not trusted. A date column must contain dates, a quantity column numbers, and an item column words. Quantity times price must give the line amount, otherwise the two are swapped. A column called MRP or selling price is refused as a cost. The model gets one correction with the reasons, and whatever is still open is left for the owner to choose.

`scripts/evaluate_layouts.py` counts a file as correct only if the kind, the heading row and every expected column are right:

| Held-out layouts | qwen3:8b | qwen2.5:7b | Name rules alone |
|---|---|---|---|
| First set of 8 | 5 | 3 | 0 |
| New set of 8, after fixing what the first set exposed | **6** | **3** | 0 |

The first set showed that a selling price could be taken for a cost, which would have made every waste figure wrong without any error message. After the second measurement three more checks were added: an outlet column may not consist of codes, a missing amount column is named in the correction request, and a combined date and time column counts as the date. The table shows the results without the last one, because it was written after seeing these layouts fail.

## Finding what matters without being asked

Small models are poor at arithmetic and good at wording, so the work is split. Code compares periods, with each weekday counted equally and exceptional days left out. A change is reported only when it is large compared with ordinary daily variation: 3 standard errors for totals, 4 for single items, because dozens of items are tested at once.

| Check | Result |
|---|---|
| 20 random datasets where nothing changes over time | No false trends. Four single days flagged as unusual |
| Planted festival week | Found with its exact dates, without being told about it |
| Planted fall in cold coffee sales | Missed at first, found after comparing with two months earlier |
| Planted rise in service complaints at one outlet | Found, and only at that outlet |

The model then picks three findings and suggests an action for each. Early versions turned a measured change into a sales target ("increase sales by 43%"), said the café was losing money, and blamed the wrong outlet. So an action is replaced by standard wording if it contains a figure, a cause, a promise, or an outlet that the finding does not mention. A free-written summary was dropped completely, because its mistakes could not be checked reliably.

## Check against a second, independent dataset

The app was then run on five sample files (45,326 sales lines, 1,144 waste entries, 345 reviews) with known patterns planted in them. The data is invented, so this tests the app and says nothing about a real business.

| Check | Result |
|---|---|
| Sales and waste totals | Equal to a separate pandas calculation: ₹64,69,690, ₹51,20,711 and ₹1,50,901 |
| Excel export's own Grand Total | Agrees to the rupee after returns |
| Importing the same rows again | 0 added |
| Planted: slow service at Outlet 2 rises from about 6% to 21% of reviews | AI found 6.2% to 20.8%, with Outlet 1 flat |
| Planted: about 600 against 200 wasted sandwiches | 599 against 201 |
| Forecast error, all items | 28% and 32%, against 37% and 40% for "same day last week" |
| Seven example questions | 5 of 7 usable at first, 7 of 7 after fixes |

The two failures were useful. "Cold Coffee" was both an item and a category, and the model silently chose the category. The word "Diwali" has no date in sales data. The app now detects such double names, and festivals marked by the owner are given to the model with their dates. Because these seven questions were used for fixing, 7 of 7 is not an accuracy estimate.

The keyword fallback was improved on the same reviews. It now gives exactly the same themes and sentiment as the AI for 302 of 344 reviews. Expect less agreement on reviews with new wording.

## Never double-counting sales

Each row gets a key made from its content plus its position among identical rows in the same file. Two genuine identical lines on one bill become copy 1 and copy 2, so both are kept. Uploading them again produces the same two keys, so nothing is added. Outlets are identified by number in the key, so renaming an outlet does not break this.

This relies on files covering complete days when they have neither bill number nor time, and the app says so on import.

## Forecast

The forecast blends a weighted average of the last six same weekdays with the recent level multiplied by weekday strength. The second part counts more while history is short. Closed days are ignored instead of being treated as zero demand, and past festival days are scaled back to normal.

The safety buffer is the item's own recent forecast error times a factor for the chosen service level. The backtest replays the last four weeks using only data available at the time, and compares with "same day last week" on the same item-days. On demo data the error (WAPE) is 34% against 43% at one outlet and 38% against 49% at the other. Errors per item are high because most items sell only a few units a day.

## What the metrics do and do not show

- **Answer success rate** counts queries that ran. It is not accuracy. Use the thumbs-up rate and the evaluation script for that.
- **Waste before and after** compares two periods. It does not prove the app caused the change. Season, sales volume and more careful logging can move it too.
- Demo data has no built-in waste improvement, so a demo can never suggest a result that did not happen.
