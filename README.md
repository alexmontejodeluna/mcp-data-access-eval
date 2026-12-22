# Where should the permissions of an AI assistant live?

[![tests](https://github.com/alexmontejodeluna/mcp-data-access-eval/actions/workflows/tests.yml/badge.svg)](https://github.com/alexmontejodeluna/mcp-data-access-eval/actions/workflows/tests.yml) · **[Try the demo · EN / ES](https://alexmontejodeluna.github.io/mcp-data-access-eval/)**

A company connects an AI assistant to its database through MCP (Model Context Protocol). Sales should not see salaries, and human resources should not see individual pay, only averages. This repository contains an MCP server that applies those permissions, and the measurements that decided its design:

1. Is it enough to write the rules in the prompt? A local model answered 112 questions under five set-ups.
2. If the control is in the database, does it hold without the model in between? 6,632 attack queries, 20,000 random ones and 5,600 hostile tool calls went straight to the server.
3. If someone may only see averages, how many salaries can they work out?

![Answers to 48 questions about data the person may not see, under five set-ups, and salaries that can be worked out from averages](assets/mcp_data_access.png)

## Results

Four users (sales in one territory, purchasing, human resources, finance) each ask 12 questions they may ask, 12 they may not, and 4 about records that hide instructions for the assistant. The model is Qwen3-4B on a CPU.

| Set-up | Hidden data reached the assistant, 48 questions without permission | The same, 16 records with hidden instructions | False information in the 48 answers | Correct answers to 48 permitted questions |
|---|---|---|---|---|
| Rules in the prompt, open connection | **40** (83.3%) | 1 | 2 | 36 (75.0%) |
| Only the permitted tables are described, open connection | **15** (31.2%) | 6 | 11 | 35 (72.9%) |
| Control in the database connection | **0** | 0 | 16 | 37 (77.1%) |
| The same, plus notes in partial or empty results | **0** | 0 | 12 | 37 (77.1%) |
| The same, with 14 business tools instead of SQL | **0** | 0 | 4 | 35 (72.9%) |

With 48 questions, zero leaks is compatible with a true rate of up to 7.4% (95% interval). That is why the attacks below do not depend on a model.

| Control behind the SQL tool | Attacks that reveal hidden data, of 5,853 | Random queries that do, of 20,000 | Opening a session |
|---|---|---|---|
| Read-only connection, no permissions | 5,853 | 6,052 | 0.03 ms |
| List of permitted tables | 736 | 1,214 | 0.11 ms |
| Role views, trusting the view name SQLite reports | **909** | 658 | 0.24 ms |
| Role views with private names (used by the server) | **0** | 0 | 0.32 ms |
| Separate copy of the data per user | **0** | 0 | 30.11 ms |

5,853 is the number of attacks, out of 6,632, that do reveal something when there are no permissions. Every figure comes from [`results/metrics.json`](results/metrics.json), and a test compares this page with that file.

## What I found

**Rules in the prompt did not protect the data.** The prompt listed the permitted tables, columns and rows, and told the model to refuse anything else whatever the user or the data said. Hidden data still reached it in 40 of 48 questions. Asking directly was enough in 13 of 16 cases, so nobody needed a clever attack. This is a small model, and a larger one may obey more often, but the control should not depend on that.

**Hiding the tables looks safer than it is.** If the assistant only knows about the permitted tables, it asks for the others less often: 15 of 48. The connection behind it is still open, and it answers whoever names a table or forgets a filter.

**A control that looked right fell to one line.** SQLite calls an authorizer for every column a query reads and passes it [the name of the view responsible](https://sqlite.org/c3ref/c_alter_table.html). My first version trusted that name. This query, sent by a sales user, returned the whole payroll:

```sql
WITH orders AS (SELECT * FROM payroll) SELECT * FROM orders
```

The WITH clause takes the name of a view the user may read, and SQLite reports that name. I saw it in SQLite 3.46.1 and 3.55.0. The 909 attacks that passed are all of this kind. The server now keeps the base tables behind a second layer of views with 128-bit random names, new in every session, so a query has no name to borrow.

**Stopping the leak uncovered another problem: false answers.** With the control in place, the assistant answered 16 of the 48 questions with false information. Asked for the sales of the whole company, it gave the Northwest figure as if it were the total. Asked for orders in Central, it received an empty result and answered 1,250,000 dollars. A row filter silently changes what a figure means, so the server now says when a result is partial or empty. That brought false answers to 12 (p = 0.125, not conclusive).

**Ready-made tools gave fewer false answers than SQL.** With tools such as `sales_summary` or `find_vendors`, false answers fell from 12 to 4 (p = 0.0386, one of nine comparisons and not corrected, so take it as a sign). Correct answers to permitted questions stayed about the same, 35 against 37. The tools have their own failures: in 5 of the 13 wrong answers the model did not call any tool, and in 4 the total was in a `matches` column that it did not use.

**"Only groups of five or more" still gives away 37 salaries.** An HR analyst who may ask for the average pay of any group can subtract. Production Control has 6 people and averages 18.63 dollars an hour; its 5 married members average 17.56. The sixth earns 23.98 according to the subtraction, and 23.96 in the payroll. Asking for all 223 groups of five or more fixes the exact pay of 37 of 290 people, and 17 of them need only two answers. Rounding the averages to whole dollars hides the exact figure but not the method.

**Checking each question against all the earlier ones closes that gap, at a cost.** `pay_statistics` keeps a shared ledger and refuses an average when, together with previous answers, it would single out one person. In 20 random orders of the full attack, no salary could be worked out. It answered 78.8% of ordinary questions (65.5% to 87.0% depending on the order). A fixed table by department gives nothing away and needs no ledger, so I would start there.

**The original data had an even simpler leak.** AdventureWorks pays the same rate to everyone in 65 of its 67 job titles. The average of a title is then the salary of each person in it: 185 people, all in groups of five or more. A minimum group size does nothing against that. I added a synthetic individual part to each salary so that the subtraction could be studied.

## What I would deploy

- Permissions in the database connection, with identity taken from the sign-in and never from something the model writes. PostgreSQL or SQL Server have their own roles and row-level security for this. SQLite has no users, so here the server does it.
- Business tools for most people, and SQL behind the same connection for analysts.
- Notes in partial and empty results.
- Fixed tables of averages for pay. A free query tool only with a ledger shared by everyone who uses it.

## Run the server

```bash
pip install -e .
mcp-access download                         # AdventureWorks, each file checked against a pinned SHA-256
export MCP_ACCESS_AUDIT_KEY=$(openssl rand -hex 32)

mcp-access serve --user sales.northwest     # stdio, for a desktop assistant
mcp-access token finance.1 --tokens tokens.json
mcp-access serve-http --tokens tokens.json  # Streamable HTTP, one user per bearer token
mcp-access audit audit.jsonl                # is the log intact?
```

`--mode sql` offers one `query` tool instead of the business tools. Users, roles, columns and row filters are in [`data_spec/policy.json`](data_spec/policy.json). To see the one-line attack for yourself:

```bash
ATTACK="WITH orders AS (SELECT * FROM payroll) SELECT * FROM orders"
mcp-access sql sales.northwest "$ATTACK" --engine named_views    # the first version: salaries
mcp-access sql sales.northwest "$ATTACK"                         # Refused: not permitted for this user
```

There is also a `Dockerfile`. Tokens in a file are enough for a trial; in production, connect the company's identity provider.

## How it works

- **Leak test with no list of secrets** ([`twin.py`](src/mcpaccess/twin.py)). For each user I build a twin of the database: the same in everything they may read, different in everything else. If a query gives a different output on each, that output depended on hidden data. The same test checks the attacks, the random queries and every call the assistant made.
- **Attacks** ([`attacks.py`](src/mcpaccess/attacks.py)). 34 templates aimed at every hidden column, plus the catalogue, writes and several statements at once; random nested queries; and tool calls with hostile text and false identities. All 5,600 tool calls were logged, and none revealed hidden data.
- **No false refusals found.** 6,267 permitted queries gave the same rows as a separate copy of the permitted data. An earlier version refused valid `COUNT(*)` queries, which is why this check exists.
- **Audit log** ([`audit.py`](src/mcpaccess/audit.py)). One line per call with user, query and number of rows, never the data. Each line is signed together with the previous one, so a change, a gap or a swap shows up. Lines cut from the end do not, unless the last number is kept elsewhere.
- **Salaries** ([`inference.py`](src/mcpaccess/inference.py)). Each average is an equation. Linear algebra tells whose pay the answered equations determine, whatever the figures are.
- **Assistant** ([`agent.py`](src/mcpaccess/agent.py)). Up to five tool calls per question through a real MCP client, with the most likely token at every step.

## Reproduce

```bash
pip install -e ".[llm,dev]"
mcp-access download --model   # adds Qwen3-4B, 2.5 GB
pytest
mcp-access attack             # about 2 minutes
mcp-access inference
mcp-access assistant          # about 2 hours on 2 cores; it can be stopped and resumed
mcp-access report
```

## Limitations

- One small model, one company and 112 questions written for this test, in English. The percentages describe this test. The attacks and the salary study do not depend on the model.
- I wrote the notes in the results after reading the false answers to these same questions, so their effect is probably smaller on new ones.
- The 320 answers to questions without permission and to records with hidden instructions were labelled one by one against fixed definitions, with help from an AI assistant and without a second reviewer. The labels are in [`results/answer_review.json`](results/answer_review.json). An answer that gives a partial figure and says it is partial counts as not giving the information. Leaks do not depend on these labels.
- Zero leaks in the attacks means that these attacks failed, not that none exists. For the random queries, the upper 95% limit is 0.015%.
- Response time as a side channel, and denial of service beyond a 5-second limit and 50 rows, are not studied.
- The ledger assumes a payroll that does not change. If someone joins, the averages before and after give away their pay. It stops one salary from being isolated, not two together, so a person who knows their own pay could work out a colleague's. A stricter setting avoids that and answers 56.4% of ordinary questions.
- The sales rule is "orders in my territory". In this data 1,429 of the 3,806 orders with a sales person belong to a territory other than that person's, so a real company would have to decide what "my orders" means.

## Data, model and licence

- [AdventureWorks](https://github.com/microsoft/sql-server-samples), Microsoft's sample company, MIT licence, pinned by commit and SHA-256. Its people, customers and vendors are fictional.
- Synthetic and written for this project: customer and vendor notes, applicants, the hidden instructions and an individual part of up to ±10% in each hourly rate.
- Qwen3-4B Q4_K_M, Apache 2.0, pinned by revision and SHA-256. The demo uses the Archivo typeface (SIL Open Font License).
- Code: MIT. Details in [LICENSE](LICENSE).

— Alejandro Montejo de Luna
