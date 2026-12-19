# Outlet Insights

Upload a café's sales file and find out what changed, what is being wasted and what to do first. A local AI model reads unfamiliar file layouts, picks the priorities and answers questions in plain English. No data leaves the laptop.

![The Insights page, with three priorities chosen by the AI model](docs/images/insights.png)

## How it works

```mermaid
flowchart LR
    A[Sales, waste or review file] --> B{Known layout?}
    B -- yes --> D[Clean rows, skip totals, remove duplicates]
    B -- no --> C[AI proposes the columns] --> C2[Code tests them against the values] --> D
    D --> E[(SQLite)]
    E --> F[Code measures changes, patterns and waste]
    F --> G[AI picks priorities and suggests actions] --> G2[Code rejects invented numbers, targets and causes] --> H[Insights page]
    E --> I[AI turns questions into SQL] --> I2[Read-only check] --> J[Answer, chart and the SQL]
```

The idea behind the design: **the model proposes, code checks.** It never calculates a figure, and the app still works when the model is off.

![A question answered with a sentence, a chart, a table and the SQL](docs/images/ask.png)

## Results

All measured on invented data, with models running on a laptop. Held-out means the cases were not used to write the prompt. The samples are small, so read these as indications.

| What was tested | qwen3:8b | qwen2.5:7b | Without AI |
|---|---|---|---|
| Unfamiliar file layouts read fully correctly (held out) | 6 of 8 | 3 of 8 | 0 of 8 |
| Business questions answered correctly (held out) | 13 of 14 | 11 of 14 | – |

- The findings picked up the patterns planted in a 45,000-line test dataset: a festival week, falling cold drink sales, a waste gap between outlets and a rise in service complaints.
- On 20 random datasets where nothing changed over time, no false trend was reported. In total, four single days were flagged as unusual.
- The demand forecast was off by 28% and 32% at the two outlets, against 37% and 40% for repeating last week.

How these were measured, and what went wrong along the way, is in [docs/DESIGN.md](docs/DESIGN.md).

## Pages

| Page | What it does |
|---|---|
| **Home** | Last 7 days of revenue, orders, waste, rating and top items per outlet, against the 7 days before |
| **Insights** | What changed, what costs money and when it is busy, with three priorities and suggested actions |
| **Ask your data** | Type a question, get a short answer, a table, a chart and the SQL behind it |
| **Demand forecast** | Quantity to prepare per item for any date, with a safety buffer and an honest accuracy check |
| **Wastage** | Quick entry form, cost per item, waste by item, reason, outlet and week |
| **Customer reviews** | Themes and sentiment per review, and a weekly report per outlet you can download |
| **Import data** | Reads messy POS exports and hand-kept Excel registers, also with headings it has never seen |
| **Usage metrics** | Questions per week, success and thumbs-up rate, response time, waste before and after |
| **Settings** | Demo mode, outlet names, AI model, backup and restore |

## Set up

You need an internet connection for the first start only.

1. **Install Python 3.10 or newer** from [python.org](https://www.python.org/downloads/). On Windows, tick **Add python.exe to PATH** in the installer.
2. **Install Ollama** from [ollama.com](https://ollama.com/download) and open it. Then open a terminal (on Windows: Command Prompt) and download the model, about 5 GB:
   ```bash
   ollama pull qwen3:8b
   ```
   You can skip this step. Everything except questions and AI review analysis works without it.
3. **Start the app.**
   - **Windows:** double-click `run_windows.bat`.
   - **Mac or Linux:** open a terminal in this folder and run `./run_mac_linux.sh`.

To see the AI read a file it does not know, switch demo mode off in **Settings** and upload [samples/unfamiliar_sales.csv](samples/unfamiliar_sales.csv) in **Import data**. Then open **Insights**. Undo the import under **Past imports** before adding your own files.

The first start takes a few minutes. After that your browser opens the dashboard at `http://localhost:8501`. Keep the terminal window open while you use the app, and close it to stop.

### First steps with your own data

1. The app opens in **demo mode** with invented figures. Look around, then go to **Settings** and switch demo mode off.
2. In **Import data**, import your sales files. On a fresh start, the outlets are set up from the names in your file. One to six outlets work, and you can change them in **Settings**.
3. Import the item list with costs (choose **Item list and costs**), or type the costs in **Wastage > Items and costs**.
4. Import your wastage registers and reviews. Old registers give you the "before" half of the waste comparison.
5. In **Demand forecast > Past festivals and events**, mark festivals such as Diwali. The app measures the change from your sales, so those days do not distort the forecast, and you can then ask about the festival by name.

Your data and the demo data are in separate files, so switching never mixes them.

## Export from the POS

Menu names differ between billing systems, so look for these things:

1. Open **Reports** and find an **item-wise sales** or **bill-wise item detail** report. It must have one line per item sold, with a date. A summary with one total per day is not enough.
2. Choose the date range. Use **complete days only**, so end at yesterday.
3. Include bill number and time if the report offers them. Without bill numbers the app cannot count orders. Without times it cannot answer "which hour" questions.
4. Export as **Excel** or **CSV**, not PDF.
5. Upload the file exactly as exported. Opening and saving it in Excel first can swap day and month in the dates.

Exports may overlap. Rows that are already stored are recognised and not counted again.

## Files the app was adapted to

| File | What the importer handles |
|---|---|
| POS Excel export | Title lines, the outlet named only in the title, date and time in one column, returns, Grand Total row |
| POS CSV export | Different column names, an outlet column, amounts such as `₹1,240.00` and `₹-190.00` |
| Wastage register | Title and blank line, dates such as `21-08-2026`, item names with odd case or spaces, TOTAL row |
| Customer reviews | Dates such as `06 Dec 2026`, ratings such as `4/5`, ratings without text. Reviewer names are not stored |
| Item list | Category, cost per unit, perishable flag |

Short extracts of such files, with invented data, are in `tests/fixtures`, so a later change cannot break them unnoticed.

## Match the columns

1. In **Import data**, upload the file. The app works out whether it holds sales, wastage, reviews or item costs.
2. It finds the heading row, even below a logo or title, and matches the columns. If the headings are unfamiliar, the AI model proposes the matches and the app tests them against the values. Open **Columns matched** to correct a choice. Fields marked * are required.
3. If the file has no outlet column, choose the outlet. The app always asks this, because exports from both outlets usually look the same.
4. Check the **preview**: new rows, rows already imported, and every skipped row with the reason. If the file has its own total row, the app checks it and tells you whether the amounts agree. Otherwise compare **Total amount in file** with the POS report.
5. Press **Import**. The column choices are remembered, so the next file with the same layout needs one click.

To practise first, stay in demo mode and import `samples/example_pos_export.csv`, an invented file with title lines, totals and a return.

Imported the wrong file? Use **Past imports > Undo**.

**Which amount to choose:** pick the line total that matches how you think of revenue, usually the net amount after discount. Do not pick a bill total that repeats on every line of the bill, because it would be counted several times.

## Troubleshooting

| Problem | What to do |
|---|---|
| **"Ollama is not running"** | Open the Ollama app, or run `ollama serve` in a terminal. Then press **Check again**. |
| **"The model is not installed"** | Run `ollama pull qwen3:8b`, or choose an installed model in Settings. |
| **Answers are slow** | The first question loads the model and takes longest. Close heavy programs, or raise the time limit in Settings. |
| **An answer looks wrong** | Open **How this was calculated**, reword the question with exact dates or item names, and give it a thumbs down. |
| **"The file could not be read"** | Remove any password. Open it in Excel, choose **Save As > CSV UTF-8**, and upload that file. |
| **Column names look wrong** | Change **Row with the column headings** on the import page. |
| **Dates are in the wrong month** | Open **Date and layout options** on the import page and change the date order. |
| **Far too many rows were skipped** | Open **Skipped rows** to see why. Usually the quantity or date column is matched wrongly. |
| **Revenue does not match the POS** | Check which amount column was chosen (with or without tax and discount), and whether returns were skipped. |
| **Mac says the script cannot be opened** | Run `chmod +x run_mac_linux.sh` in a terminal in this folder, then start it again. |
| **Setup failed** | Check the internet connection, delete the `.venv` folder and start again. |

## Your data

All data is in the `data` folder: `outlet_insights.db` (yours), `demo.db` and `settings.json`. Download a backup from **Settings** every week. Git ignores this folder, so your figures are not published with the code.

## Known limits

- The AI can misread a question and still give a confident answer. The accuracy figures are in [docs/DESIGN.md](docs/DESIGN.md). Check the SQL before an important decision.
- Sales are not the same as demand. On days an item sold out, the forecast sees only what was sold.
- Returns are skipped, not subtracted, so revenue can be slightly higher than the POS total.
- The same sale in two files with **different layouts**, such as a POS export and a hand-kept register, cannot be matched line by line. The app warns you when this may happen.

## For developers

```bash
python -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/pytest
.venv/bin/python scripts/evaluate_questions.py qwen3:8b
.venv/bin/python scripts/evaluate_layouts.py qwen3:8b
```

```
app.py                 page navigation
views/                 one file per page, display only
outlet_insights/       all logic, testable without a browser
  column_rules.py      column names the importer recognises (edit this for a new POS)
  parsing.py           dates, times, rupee amounts
  layout_ai.py         model reads unknown layouts, code tests the result
  insights.py          finds changes and patterns, model picks priorities
  importer.py          file reading, header detection, cleaning, duplicate handling
  sql_safety.py        runs model-written SQL on a locked-down connection
  ask.py               question to SQL to checked answer
  reviews.py           theme classification and weekly report
  forecast.py          forecast, backtest, prep quantity
tests/                 pytest suite, no Ollama needed
scripts/               accuracy check against the real model
```

The reasons behind the main decisions are in [docs/DESIGN.md](docs/DESIGN.md).

## Licence

[MIT](LICENSE). Built with the help of Claude Code. All sample data is invented.
