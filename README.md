![tag:innovationlab](https://img.shields.io/badge/innovationlab-3D8BD3)
![tag:hackathon](https://img.shields.io/badge/hackathon-5F43F1)

# TableFlow

**A restaurant floor manager that lives in ASI:One chat.** Guests run their whole meal from one chat: join a table by QR code, check allergens, order, call the server, split and pay the bill. Staff run the dining room from another: live table timers, seating, waitlist, requests, cleaning and analytics. A third agent watches every table's clock and pages staff when something is overdue.

Built for SJSU Fetch-a-thon 2026.

| | |
|---|---|
| Demo video | [Loom](https://www.loom.com/share/1ee9a292e82e4eb2866a0e52ccff423f) |
| Write-up | [`WRITEUP.md`](WRITEUP.md) |
| Guest Concierge | [Chat in ASI:One](https://asi1.ai/ai/agent1qdefm4gzgvlv83aywv43zfr8pl07dkcgfny3rlqu3waqtul7pne2yld057m) · [Agentverse profile](https://agentverse.ai/agents/details/agent1qdefm4gzgvlv83aywv43zfr8pl07dkcgfny3rlqu3waqtul7pne2yld057m/profile) |
| Staff Console | [Chat in ASI:One](https://asi1.ai/ai/agent1qd0w5um39hz2xy8v6rcuyhd7r0ldku9aczq7xw7uhrqqd5kzzaegq2pq62s) · [Agentverse profile](https://agentverse.ai/agents/details/agent1qd0w5um39hz2xy8v6rcuyhd7r0ldku9aczq7xw7uhrqqd5kzzaegq2pq62s/profile) |

## Screenshots

From the recorded demo, live in ASI:One.

| Guest | Staff |
|---|---|
| ![Guest chat: the order has been sent to the kitchen](docs/guest-order.jpg) | ![Staff chat: the floor card, tables that need attention first](docs/staff-floor.jpg) |
| The order is with the kitchen; the home card offers the next actions. | The floor card lists the tables that need attention first. |
| ![Guest chat: the bill with tax and tip, then the paid card](docs/guest-paid.jpg) | ![Staff chat: the analytics card](docs/staff-analytics.jpg) |
| The bill, then the paid card. Payment is test mode. | The `stats` card, computed from the event log. |

## Why a restaurant would hire it

**The buyer** is the owner or general manager of an independent walk-in restaurant: no host-stand software, a paper waitlist, and a manager who is also running food.

**The job** is a floor manager that never looks away. TableFlow keeps a clock on every table and speaks up only when a threshold passes:

| Situation | Alert after |
|---|---|
| Party seated, no order taken | 5 minutes |
| Guest request unanswered | 3 minutes |
| Check requested, not settled | 5 minutes |
| Table paid, not cleared | 4 minutes |
| Table held, party has not arrived | 10 minutes |

When a table is cleaned, it names the waiting party that fits it best. There is no app of ours to install and no hardware: staff and guests use ASI:One chat. Table state is registered through chat cards and QR joins, not inferred from cameras or sensors.

**What it reports.** The manager's `stats` card is computed from the event log in [`core/analytics.py`](core/analytics.py):

- parties, covers, net sales, net sales per cover and per available seat-hour
- median table turn, overall and by table size
- seat utilization, and seats left empty at seated tables
- wait for a table (median and 90th percentile), the share of wait quotes that held, and parties that left the waitlist
- service requests and how fast they were answered, per server too
- timer alerts, items marked out, no-shows
- median minutes per stage of a visit, with the slowest controllable stage named

The `staffing` card turns the last 14 days into servers needed per hour for each weekday.

**What is and is not proven.** The history behind those cards is simulated by `scripts/simulate_night.py`; it shows what the reports look like and is not evidence from a real restaurant. Activity from live chats is logged for real and feeds the same reports. There is no measured revenue result yet. [`WRITEUP.md`](WRITEUP.md) section 5 models what it could be worth to one restaurant, with every assumption stated.

## Agents

| Agent | Address | Who uses it |
|---|---|---|
| Guest Concierge (`paseo-guest-concierge`) | `agent1qdefm4gzgvlv83aywv43zfr8pl07dkcgfny3rlqu3waqtul7pne2yld057m` | Customers, in ASI:One |
| Staff Console (`paseo-staff-console`) | `agent1qd0w5um39hz2xy8v6rcuyhd7r0ldku9aczq7xw7uhrqqd5kzzaegq2pq62s` | Restaurant staff, in ASI:One, after PIN sign-in |
| Floor Watch (`paseo-floor-watch`) | `agent1qfz5s0fdxescma8cvvrw4yq8y49a687kwldk82epp8jlf6rngqzqgpt7afk` | Nobody; runs on a timer and is not listed on Agentverse |

These are the addresses of the demo deployment. An address is derived from its seed, so with your own seeds yours will differ; `run.py` prints them.

## Try it in ASI:One

**Staff Console**

```
login PASEO 9001
seat Rivera 4
floor
T5
requests
clean T5
86 salmon
stats
staffing
```

`9001` is the demo manager. Host is `2002`, server is `3003`. These are demo PINs for a demo database that holds no real customer or payment data. Five wrong attempts lock sign-in for 5 minutes, and a staff session expires after 12 hours.

**Guest Concierge, before joining a table**

```
how long is the wait for 4?
waitlist
```

**Guest Concierge, at a table**

Join codes change every time a table is cleaned, so there is no fixed code. Seat a party in the Staff Console, open the table (for example `T5`) and use the code it shows, or scan its QR card.

```
join <code>
does the pad thai have peanuts?
I'll have the burger and a lemonade
can we get some water
can we get the bill
```

## How it works

Table lifecycle: `available → held → seated → ordered → served → check_requested → paid → dirty → available`

- **Guests** join with the code under the table QR and only ever see their own table. When the last share of the bill is paid, the table goes to `dirty` and the team is paged to clean it.
- **Staff** move a table along with one tap: Order taken, Mark served, Settle at counter, Party left: clear. Tapping "cleaned" makes the table available with a new join code, and the console proposes the best-fit party from the waitlist.
- **Floor Watch** checks every table against the thresholds above every 30 seconds. Pages go to staff phones through ntfy.sh and show as a banner on the console.
- **Math is code, not a model.** Wait quotes are a queue simulation over predicted table-free times. Seating picks the smallest table that fits and the least-loaded server. Bill shares use largest-remainder rounding so they add up to the cent.
- **Allergens** are a lookup in the menu record. Missing data returns "can't confirm" and never a guess.
- **Out-of-stock items**: staff mark an item out and guest menus show it as sold out at once. Availability is checked again when an order is confirmed.
- **Payment**: the bill splits evenly, by item, or by custom percentages, with a tip from 0 to 30%. Each guest pays their own share through the Fetch.ai Agent Payment Protocol. With a Stripe test key, the Guest Concierge creates a Stripe test-mode checkout for exactly the share stored in the database and records the share only after Stripe confirms it is paid. Without one, the share is recorded as a test-mode payment. Live keys are refused; no real money moves.

## Architecture

```
Guest in ASI:One                       Staff in ASI:One
  Chat Protocol + cards                  Chat Protocol + cards
  Payment Protocol                            |
      |                                       |
      v                                       v
+-----------------+   FloorEvent    +-----------------+   FloorEvent   +---------------+
| Guest Concierge | --------------> |  Staff Console  | <------------- |  Floor Watch  |
|  mailbox agent  | <-------------- |  mailbox agent  |                | 30 s interval |
+-----------------+   GuestNotice   +-----------------+                +---------------+
      |                                  |       |                            |
      |                                  |       +--> ntfy.sh --> staff phones
      v                                  v                                    v
+--------------------------------------------------------------------------------------+
| core/   floor state machine, waitlist, menu, orders, billing, analytics, paging       |
|         one SQLite database with an event log                                         |
+--------------------------------------------------------------------------------------+
```

Each agent is its own process on its own port, started by `run.py`. `agents/guest_logic.py` and `agents/staff_logic.py` hold all behaviour as plain functions of (database, sender, text) with no uAgents imports, which is what the tests exercise. The guest module has no access to floor-wide queries, so a guest can only ever be shown their own table.

## Fetch.ai tech used

| What | Where | How it is used |
|---|---|---|
| Agent Chat Protocol | [`agents/guest_agent.py`](agents/guest_agent.py), [`agents/staff_agent.py`](agents/staff_agent.py) | Both public agents include `chat_protocol_spec`, acknowledge every message, and always answer |
| ASI:One Interactive Cards | [`agents/common.py`](agents/common.py), [`agents/guest_logic.py`](agents/guest_logic.py), [`agents/staff_logic.py`](agents/staff_logic.py) | Custom, form, review and carousel cards, and a resource picker for the floor map. Every card is sent with a complete text answer |
| Agent Payment Protocol | [`agents/payments.py`](agents/payments.py), [`agents/guest_agent.py`](agents/guest_agent.py) | The Guest Concierge is the seller: `RequestPayment` for a guest's share, then `CompletePayment` or `CancelPayment` after checking the Stripe session on `CommitPayment` |
| Three agents, typed messages | [`agents/messages.py`](agents/messages.py), [`agents/floor_watch.py`](agents/floor_watch.py) | `FloorEvent` from Guest Concierge and Floor Watch to Staff Console; `GuestNotice` back to the Guest Concierge. Receivers check the sender address |
| Agentverse mailbox | [`agents/guest_agent.py`](agents/guest_agent.py), [`agents/staff_agent.py`](agents/staff_agent.py), [`run.py`](run.py) | The two public agents run locally with `mailbox=True` and publish their README and chat manifest to Agentverse |
| ASI:One model | [`core/llm.py`](core/llm.py) | `asi1-mini` classifies a seated guest's free text when no rule matches. It never answers allergen questions and never changes state by itself |

## Run it

You need Python 3.11 or 3.12, [uv](https://docs.astral.sh/uv/), and an [Agentverse](https://agentverse.ai) account to connect the agents' mailboxes.

```bash
uv sync --python 3.12
cp .env.example .env
```

Make three seeds, one per agent, and put them in `.env` as `GUEST_AGENT_SEED`, `STAFF_AGENT_SEED` and `WATCH_AGENT_SEED`. Run this three times:

```bash
python -c "import secrets; print(secrets.token_hex(32))"
```

Everything else in `.env` is optional: an ASI:One API key for free-text understanding, an ntfy.sh topic for phone pages, and Stripe test keys (`sk_test_…`, `pk_test_…`) for Stripe test-mode checkout. Never commit `.env`.

```bash
uv run python scripts/simulate_night.py   # two weeks of simulated history for analytics
uv run python run.py                      # start the three agents
```

`run.py` prints each agent's address and an Agentverse inspector link. Open the link for the Guest Concierge and the Staff Console while signed in to Agentverse and choose **Connect → Mailbox**; they are then reachable from ASI:One. Set `GUEST_CHAT_URL` in `.env` to your own Guest Concierge chat link so the table QR codes open your agent.

Other commands:

```bash
uv run pytest                          # core logic, a full evening through both agents, guest privacy
uv run python scripts/client_sim.py    # runs the real agents locally and plays a service over the chat protocol
uv run python scripts/make_qr.py       # printable QR card per table into ./qr
uv run python scripts/preflight.py     # checks the configuration before a demo
uv run python scripts/demo_reset.py --yes   # backs up the database, then resets the live floor to an empty starting state
```

## Repository layout

```
agents/    the three uAgents, their chat logic, payment protocol and Agentverse READMEs
core/      floor state machine, waitlist, menu, orders, billing, analytics, paging, SQLite
scripts/   simulation, local end-to-end check, QR cards, preflight, demo reset
seed/      the demo restaurant: tables, staff, menu with ingredients and allergens
tests/     pytest suite
docs/      screenshots
run.py     starts all three agents
```

## Limits

- One demo restaurant ("Paseo Kitchen"), which is not a real business. Menu, staff and tables are sample data in `seed/restaurant.json`.
- The analytics history is simulated. No figure in this repo comes from a real restaurant.
- Payments are test mode only. Whether ASI:One shows its own payment sheet depends on the ASI:One client; a hosted Stripe test checkout link (`pay link`) is the fallback.
- Table status is only as accurate as the steps staff and guests register in chat. There are no cameras or sensors, and no POS or kitchen-display integration.
- No reservations, takeout or delivery.
- The agents run on one machine with one SQLite database, and must be running for the chats to answer.
- Join codes change on every clean, so a printed QR card goes stale; re-run `scripts/make_qr.py` or read the code from the Staff Console.
- The floor map view renders on ASI:One web only; the list view works everywhere.
- Notices to guests appear on their next message unless `PUSH_TO_CHAT=1`. Staff alerts appear on the next console card; phone pages need an ntfy.sh topic, which anyone who knows the topic name can read.
- Chart and QR images on cards are rendered by quickchart.io and api.qrserver.com from data in the image URL.
- Allergen answers are only as good as the restaurant's menu record.
- The PINs above are demo PINs. A real deployment would need per-person credentials.

## License

MIT. See [`LICENSE`](LICENSE).
