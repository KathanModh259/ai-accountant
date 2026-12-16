# AI Accountant for Namma Oota Kitchens

A Telegram bot that answers a restaurant owner's money questions straight from the books. Ask by typing or with a voice note and you get the answer back in the chat, with a PDF or Word copy one tap away. Every rupee in the reply is computed from the data sheet, and the reply says which rows it came from.

- **Telegram bot:** `https://t.me/NammaOotaAccountantBot`
- **Web chat (same brain, no Telegram needed):** `https://ai-accountant-rdwy.onrender.com`
- **Demo video:** `https://drive.google.com/file/d/16K0fG-yCCrMNBHZeBNHVe9qds6_54s0I/view?usp=sharing`

```
You:  How much did Zomato pay us in October, and does it match our sales?
Bot:  Zomato paid ₹23,00,066.65 in October (38 settlements, all found in the bank by UTR).
      POS shows ₹28,83,611 of Zomato sales in October. Yes, it matches on sales: the 40
      settlements covering October report ₹32,38,224 of orders, exactly the POS figure for
      those weeks. The payout is lower because of commission (20%), GST on it, ads,
      penalties and TDS (25.1% in total). To chase: ₹6,800 paid short and ₹1,18,926.12
      never arrived (2 settlements).                         [📄 PDF] [📝 Word] [🔎 Sources]
```

## How it works

```
Telegram (text / voice note)          Web chat (text / mic)
        │  webhook                            │
        ▼                                     ▼
   app/bot.py ──► Whisper (Groq) speech-to-text ──► app/agent.py
                                                    │
                     ┌──────────────────────────────┤
                     ▼                              ▼
       LLM picks a tool + arguments        Keyword router (no LLM)
       (Groq Llama 3.3 70B → Gemini)       fallback + follow-up memory
                     │                              │
                     └───────────► app/tools.py ◄───┘
                                   13 finance tools, pandas only
                                        │
                                   app/data.py  ← cleans all 13 tabs once,
                                        │         keeps the sheet row number of every record
                                        ▼
               Answer (headline, tables, sources, data notes)
                     │                │
        short LLM summary on top      PDF / Word export
        (every number checked
         against the tool output)
```

**The LLM never does arithmetic.** It only decides *which* calculation to run (e.g. `aggregator_reconciliation(aggregator="Zomato", month="October", by_outlet=true)`) and then writes a one-to-three sentence answer on top. A number guard pulls every figure out of that sentence and checks it appears in the tool's output. If one doesn't, the sentence is dropped and the bot sends only the computed answer. If both LLMs are down or no key is set, a keyword router answers the common questions on its own.

### The tools

| Tool | Answers |
|---|---|
| `aggregator_reconciliation` | What Swiggy/Zomato paid, whether it matches POS sales, the sales-to-payout bridge, short and missing payouts, per-outlet gaps |
| `vendor_payables` | Who we owe, how much, ageing buckets, vendors not paid at all, one vendor's bills |
| `cash_forecast` | Day-by-day bank balance for the next N days if we pay overdue (or all) vendors |
| `outlet_performance` | Outlet ranking: net sales, growth, AOV, delivery share, sales per seat |
| `sales_report` | Any sales metric by outlet / channel / month / weekday / day |
| `catering_receivables` | What corporate clients owe, overdue invoices |
| `cash_controls` | Cash billed vs counted vs deposited, petty cash, UPI rung as cash |
| `bank_summary` | Money in and out by type for a month, opening/closing balance |
| `purchases_report` | Purchases by category, location or vendor |
| `outlet_profile` | One-page view of a single outlet |
| `business_snapshot` | "How are we doing?" in one message |
| `data_quality` | What was messy, what was fixed, which checks pass |
| `search_transactions` | Find bank lines by text or amount |

## How I check the numbers

1. **Tie-out to the sheet's own totals** (`app/checks.py`, run on every start-up and shown with `/checks`):

   | Check | Result |
   |---|---|
   | Net sales by outlet × month = Summary tab (27 cells) | pass |
   | Net sales by channel × month = Summary tab (18 cells) | pass |
   | Purchases, paid and balance by location = Summary tab | pass |
   | Vendor outstanding and every ageing bucket = Vendor payables tab (50 vendors) | pass |
   | Open balances (payables, catering receivable, payouts pending, short receipts, bank closing) = Summary tab | pass |
   | All 208 aggregator settlements: order value and commission = POS rows for that outlet, channel and week | pass |
   | Payout expected = order value − commission − GST − penalties − ads − TDS | pass |
   | All 190 received payouts found in the bank by UTR, same amount and date | pass |
   | Bank running balance has no breaks across 2,087 lines | pass |
   | Vendor payments in bank = amount paid on bills; catering receipts = amount received | pass |
   | POS: gross − discounts − loyalty = net on all 2,946 rows | pass |

2. **Tests for the assignment questions** (`tests/test_numbers.py`, `pytest -q`, 18 tests). Expected values come from the Summary and Vendor payables tabs where they exist. Where they don't, I recomputed them a second way by reading raw cells with openpyxl instead of the pandas pipeline.
3. **Every answer cites its rows**, e.g. *"Aggregator payouts: Zomato settlements covering Oct 2026 sales, 40 rows (74-145)"*. Tap 🔎 Sources in Telegram or say "sources".
4. **Number guard** on anything the LLM writes (above).

## Messy data: what was found and how it's handled

| Where | Problem | Handling |
|---|---|---|
| Purchase invoices | `Invoice date` mixes real dates with text in 3 formats (`01-09-2026`, `02/09/26`, `04 Sep 2026`), 40 rows | Parsed day-first; flagged |
| Purchase invoices | 49 bills spell the vendor differently from the master (`SRINIVASA PAPER PRODUCTS`, `Malnad Oil`, `Shri Laxmi Fuel…`) | Joined on Vendor ID, never on name |
| Purchase invoices | "Green Valley" and "Shree Balaji" on bills each belong to several vendors | The bot asks which one instead of guessing |
| Purchase invoices | 10 bills charge GST with no vendor GSTIN (₹70,783 of input credit at risk) | Flagged |
| Petty cash | Outlet given as code (`BLR01`) on 24 rows | Mapped via outlet master |
| Cash-UPI variance | Misspelt outlets (`Indira Nagar`, `Kormangala`, `Malleswaram`) | Fuzzy-matched to the master |
| Bank statement | 127 cash deposits name only the cashier (`CASH DEPOSIT BY NAVEEN`) | Mapped to outlet via the cashier list |
| Bank statement | Aggregator UTR sits inside a truncated narration, not in `Ref no` | Extracted from narration; all 190 matched |
| Bank statement | 6 catering receipts say only `PMT`; 6 vendor payments have no matching payment ref | Flagged as linking gaps (totals still agree) |
| Bank statement | UPI/card settlements and rent identified by MID or short names | Mapped via Outlets (UPI/card MIDs, restaurant IDs) |
| Aggregator payouts | 7 short payments (₹15,710) and 2 never received (₹1,18,926.12) | Shown in every payout answer as "to chase" |
| Aggregator payouts | Weekly settlements cross month ends; 30 Nov sales not settled yet | Matched week by week; timing difference explained |
| Catering invoices | One invoice dated 1 Dec, after the period | Kept, flagged |
| Vendors | 5 active vendors have a blank GSTIN | Flagged |

## Assumptions

- **Today = 30 Nov 2026**, the date the data pack is "as of". "Last month" = November 2026, "this week" = 1-7 Dec 2026. Set `AS_OF_DATE` to change it.
- **Sales** means POS *net sales* (after discounts and loyalty, before 5% GST), the same basis as the Summary tab.
- **"How much did Zomato pay us in October"** = settlements whose payout date is in October, and the amounts actually received. Every one is confirmed against a bank credit by UTR. **"Does it match"** is checked week by week: each settlement's order value against POS sales for the same outlet and week. A calendar month can't match a weekly payout cycle exactly, and the bot explains that difference.
- **Per-outlet payout gap** = POS sales in the settlement weeks covering the month − money received. It is split into normal fees and money the aggregator still owes (short or unpaid).
- **Overdue** = due date before 30 Nov 2026, the same rule as the Vendor payables tab.
- **Cash forecast:** starts from the bank's closing balance. Recurring items repeat their last date and amount (salary on the 1st, rent on the 5th, BESCOM on the 12th, GST around the 20th). Pending Swiggy/Zomato settlements and catering invoices arrive on their due dates. Card sales settle net of the 1.8% MDR measured in the data. Daily takings are an estimate from November's average and are marked `~`. Payouts that never arrived and overdue catering are left out, to stay conservative.
- **Outlet "best"** = highest net sales. Profit by outlet is not shown because most food is bought by the central kitchen and salaries aren't split by outlet, so any outlet margin would be made up.
- **Calls:** Telegram bots can't receive phone calls, so the bot takes voice notes instead. They are transcribed with Whisper, and the bot echoes what it heard before answering.

## What I added beyond the brief

- Follow-ups that remember context: *"what about Swiggy?"*, *"and September?"*, *"for each outlet"*, *"send that as PDF"*
- A sales-to-payout bridge (commission, GST, penalties, ads, TDS) and a list of settlements to chase, with the aggregator's own remarks
- A day-by-day cash forecast, with the lowest point of the week and a verdict
- Cash leakage check: cash billed vs counted vs petty cash vs deposited, and UPI rung up as cash
- Ambiguous vendor names get a "which one did you mean?" reply instead of a guess
- Inline buttons for PDF, Word, Sources and two suggested follow-up questions
- A web chat page with a mic button, as a second live link
- Works without any LLM key (keyword router) and falls back from Groq to Gemini

## Run it

```bash
pip install -r requirements.txt
cp .env.example .env          # add TELEGRAM_BOT_TOKEN and GROQ_API_KEY (or GEMINI_API_KEY)
pytest -q                     # 18 tests, includes all reconciliation checks
python -m app.checks          # just the tie-outs
python -m app.cli "Which outlet did best last month?"   # terminal, no Telegram
python -m app.bot             # Telegram bot, long polling, no public URL needed
uvicorn app.main:app --reload # web chat on http://localhost:8000 (+ webhook if PUBLIC_URL is set)
```

**Deploy (Render, free):** push this repo, then *New → Blueprint* and pick the repo (it reads `render.yaml`). Fill in `TELEGRAM_BOT_TOKEN`, `TELEGRAM_BOT_USERNAME`, `GROQ_API_KEY`, `GEMINI_API_KEY`. On start-up the app registers its own Telegram webhook at `https://<app>.onrender.com/telegram`. Free instances sleep after 15 minutes idle, so the first message after a pause takes about 30-50 s. A free uptime pinger hitting `/health` every 10 minutes avoids that.

The data file is `data/restaurant.xlsx` (the dummy data pack, downloaded as .xlsx). Point `DATA_PATH` at another export to use a different file.

## Project layout

```
app/data.py       load + clean all 13 tabs, keep sheet row numbers, log every fix
app/tools.py      the finance tools (pure pandas, return an Answer)
app/checks.py     tie-outs against the Summary / Vendor payables tabs and the bank
app/agent.py      LLM tool routing, follow-up memory, summary + number guard
app/router.py     no-LLM keyword router and follow-up resolver
app/llm.py        Groq / Gemini (OpenAI-compatible) + Whisper speech-to-text
app/bot.py        Telegram updates: text, voice notes, buttons, files
app/main.py       FastAPI: webhook, web chat, PDF/Word download
app/exporter.py   PDF (reportlab) and Word (python-docx)
tests/            numbers vs sheet, routing, follow-ups, number guard
```

## How I used AI tools

I built and deployed this using AI coding assistants (Claude and Gemini) as engineering partners:

- **Code & data profiling:** AI helped profile all 13 tabs of the Excel workbook, write the pandas cleaning pipeline, 13 finance tools, Telegram/web handlers, PDF/Word exporters, and the 18-test verification suite (Summary tab tie-outs and `openpyxl` cross-checks).
- **My role & deployment:** I reviewed the accounting definitions and assumptions (weekly vs calendar month aggregator settlement matching, overdue cutoff, conservative cash forecast rules), set up the bot credentials and Render deployment, resolved the active Groq model and Telegram webhook secret formatting during live deployment, tested all flows (text, follow-ups, voice notes, PDF export) on Telegram, and recorded the demo video.
- **Core guardrail:** The design choice that matters most is that the LLM only routes questions and phrases replies; it never computes a number, and a number guard verifies every figure in its summary against the pandas tool output.
