![tag:innovationlab](https://img.shields.io/badge/innovationlab-3D8BD3)
![tag:hackathon](https://img.shields.io/badge/hackathon-5F43F1)

# TableFlow

A two-sided restaurant floor agent for ASI:One. Guests run their whole meal from one chat (join a table by QR code, check allergens, order, call the server, split and pay the bill). Staff run the dining room from another (live table timers, seating, waitlist, requests, cleaning, analytics). A third agent watches every table's clock and pages staff when something is overdue.

It gives a restaurant what a camera-based table monitor gives (table status, a timer per table, "no waiter for 5 minutes", "table free but not cleared", "which table frees first", peak-hour staffing) without cameras: every state change is registered through chat cards and QR joins, so the data is exact.

Built for SJSU Fetch-a-thon 2026.

## Why a restaurant would hire it

**The buyer** is the owner or general manager of an independent walk-in restaurant: no host-stand software, a paper waitlist, and a manager who is also running food.

**The job** is a floor manager that never looks away. TableFlow keeps a clock on every table and speaks up only when a threshold passes: a party seated 5 minutes with no order, a request unanswered for 3, a check waiting 5, a paid table still uncleared after 4, a held table with no arrival after 10. When a table is cleaned it names the waiting party that fits it best. There is nothing to install: staff and guests use ASI:One chat.

**What it reports.** The manager's `stats` card is computed from the event log in [`core/analytics.py`](core/analytics.py):

- parties and covers, net sales (food and drink, before tax and tip), net sales per cover, and net sales per available seat-hour
- median table turn, overall and by table size
- seat utilization, and seats left empty at seated tables
- wait for a table (median and 90th percentile), the share of wait quotes that held (actual wait within 5 minutes of the quoted range), and parties that left the waitlist
- service requests and how fast they were answered (median and 90th percentile), per server too
- timer alerts, items marked out, no-shows
- median minutes per stage of a visit (seated to order taken, order to served, eating, check to paid, paid to table clean), with the slowest controllable stage named

The `staffing` card turns the last 14 days into servers needed per hour for each weekday, at one server per 4 occupied tables, and compares the server-hours with staffing the peak all day.

**What is and is not proven.** The history behind those cards in this repo is simulated by `scripts/simulate_night.py`. It shows what the reports look like; it is not evidence from a real restaurant. Activity from live chats is logged for real and feeds the same reports. There is no measured revenue result yet; [`WRITEUP.md`](WRITEUP.md) section 5 models what it could be worth to one restaurant, with every assumption stated. The stages TableFlow times are the ones a published time study found slowest and most variable: in one casual-dining restaurant, about 14 of 53 minutes fell after the check was dropped ([Kimes, Cornell, 2004](https://ecommons.cornell.edu/server/api/core/bitstreams/2baf3e15-cfd5-403d-9397-793aec70f8cc/content)).

## Demo

- Demo video: [Loom](https://www.loom.com/share/1ee9a292e82e4eb2866a0e52ccff423f)
- ASI:One shared chat: _add link_
- Guest Concierge on Agentverse: [profile](https://agentverse.ai/agents/details/agent1qdefm4gzgvlv83aywv43zfr8pl07dkcgfny3rlqu3waqtul7pne2yld057m/profile)
- Staff Console on Agentverse: [profile](https://agentverse.ai/agents/details/agent1qd0w5um39hz2xy8v6rcuyhd7r0ldku9aczq7xw7uhrqqd5kzzaegq2pq62s/profile)
- Screenshots: _add images_ (see [`docs/README.md`](docs/README.md) for the four shots to take and their file names)

## Agents

| Agent | Address | Who uses it |
|---|---|---|
| [Guest Concierge](https://asi1.ai/ai/agent1qdefm4gzgvlv83aywv43zfr8pl07dkcgfny3rlqu3waqtul7pne2yld057m) (`paseo-guest-concierge`) | `agent1qdefm4gzgvlv83aywv43zfr8pl07dkcgfny3rlqu3waqtul7pne2yld057m` | Customers, in ASI:One |
| [Staff Console](https://asi1.ai/ai/agent1qd0w5um39hz2xy8v6rcuyhd7r0ldku9aczq7xw7uhrqqd5kzzaegq2pq62s) (`paseo-staff-console`) | `agent1qd0w5um39hz2xy8v6rcuyhd7r0ldku9aczq7xw7uhrqqd5kzzaegq2pq62s` | Restaurant staff, in ASI:One, after PIN sign-in |
| Floor Watch (`paseo-floor-watch`) | `agent1qfz5s0fdxescma8cvvrw4yq8y49a687kwldk82epp8jlf6rngqzqgpt7afk` | Nobody; runs on a timer |

These are the addresses of the demo deployment. An address is derived from its seed, so if you run the code with your own seeds your addresses will differ from this table; `run.py` prints yours.

## Try it in ASI:One

Staff:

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

Guest, before joining a table:

```
how long is the wait for 4?
waitlist
```

Guest, at a table. Join codes rotate every time a table is cleaned, so there is no fixed code: seat a party in the Staff Console, open the table (for example `T5`) and use the code it shows, or scan its QR card.

```
join <code>
does the pad thai have peanuts?
I'll have the burger and a lemonade
can we get some water
can we get the bill
```

## How it works

Table lifecycle: `available → held → seated → ordered → served → check_requested → paid → dirty → available`

- **Guests** join with the code under the table QR. They only ever see their own table. They can add a note to an order, and the order's status shows on their home card. When the last share of the bill is paid, the table goes to `dirty` and the team is paged to clean it.
- **Staff** move a table along with one tap: Order taken, Mark served, Settle at counter, Party left: clear. Settling and clearing ask for confirmation first. Tapping "cleaned" makes the table available with a new join code, and the console proposes the best-fit party from the waitlist.
- **Floor Watch** checks every 30 seconds: seated with no order for 5 minutes, request unanswered for 3, check waiting 5, uncleared 4, held with no arrival 10. Pages go to staff phones through ntfy.sh and show as a banner on the console.
- **Math**: wait quotes are a queue simulation over predicted table-free times; seating picks the smallest table that fits and the least-loaded server; bill shares use largest-remainder rounding so they add up to the cent; analytics are queries over an event log.
- **Allergens** are a lookup in the menu record. Missing data returns "can't confirm" and never a guess.
- **Out-of-stock items**: staff mark an item out and guest menus show it as sold out at once. Availability is checked again when an order is confirmed, so an order containing a sold-out item is refused and nothing is ordered.
- **Payment**: the bill splits evenly, by item, or by custom percentages, with a tip from 0 to 30%. Each guest pays their own share through the Fetch.ai Agent Payment Protocol. With a Stripe test key in `.env`, the Guest Concierge creates a Stripe test-mode checkout for exactly the share stored in the database, sends a `RequestPayment`, and records the share only after Stripe confirms that session is paid. A declined payment leaves the share due. If ASI:One does not show its payment sheet, `pay link` returns a Stripe-hosted test checkout link, and `paid` checks it. Without a Stripe key, or with a key that is not a test key, the share is recorded as a test-mode payment. No real money moves in any of these cases.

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
| ASI:One Interactive Cards | [`agents/common.py`](agents/common.py), [`agents/guest_logic.py`](agents/guest_logic.py), [`agents/staff_logic.py`](agents/staff_logic.py) | Custom, form, review and carousel cards, and a resource picker for the floor map. Every card is sent with a complete text answer, and clicks are parsed whether they arrive as JSON or as planner prose |
| Agent Payment Protocol | [`agents/payments.py`](agents/payments.py), [`agents/guest_agent.py`](agents/guest_agent.py) | The Guest Concierge is the seller: `RequestPayment` for a guest's share, then `CompletePayment` or `CancelPayment` after checking the Stripe session on `CommitPayment`; `RejectPayment` leaves the share due. Stripe test mode when `STRIPE_SECRET_KEY` is a test key; live keys are refused |
| Three agents, typed messages | [`agents/messages.py`](agents/messages.py), [`agents/floor_watch.py`](agents/floor_watch.py) | `FloorEvent` from Guest Concierge and Floor Watch to Staff Console; `GuestNotice` back to the Guest Concierge. Receivers check the sender address |
| Agentverse mailbox | [`agents/guest_agent.py`](agents/guest_agent.py), [`agents/staff_agent.py`](agents/staff_agent.py), [`run.py`](run.py) | The two public agents run locally with `mailbox=True` and publish their README and chat manifest to Agentverse |
| ASI:One model | [`core/llm.py`](core/llm.py) | `asi1-mini` classifies a seated guest's free text when no rule matches. It never answers allergen questions and never changes state by itself. Optional: without a key the agents still work |

## Run it

You need Python 3.11 or 3.12, [uv](https://docs.astral.sh/uv/), and an [Agentverse](https://agentverse.ai) account (to connect the agents' mailboxes so ASI:One can reach them).

```bash
uv sync --python 3.12
cp .env.example .env
```

Make three seeds, one per agent, and put them in `.env` as `GUEST_AGENT_SEED`, `STAFF_AGENT_SEED` and `WATCH_AGENT_SEED`. Run this three times:

```bash
python -c "import secrets; print(secrets.token_hex(32))"
```

Everything else in `.env` is optional: an ASI:One API key for free-text understanding, an ntfy.sh topic for phone pages, and `STRIPE_SECRET_KEY` with `STRIPE_PUBLISHABLE_KEY` (Stripe test keys, starting `sk_test_` and `pk_test_`) for Stripe test-mode checkout. Never commit `.env`.

```bash
uv run python scripts/simulate_night.py   # two weeks of simulated history for analytics
uv run python run.py
```

`run.py` prints each agent's address and an Agentverse inspector link. Open the link for the Guest Concierge and the Staff Console while signed in to Agentverse, choose **Connect → Mailbox**, and they become reachable from ASI:One. Then set `GUEST_CHAT_URL` in `.env` to your own Guest Concierge chat link so the table QR codes open your agent.

Other commands:

```bash
uv run pytest                          # the test suite: core logic, a full evening through both agents, guest privacy
uv run python scripts/client_sim.py    # runs the real agents locally and plays a service over the chat protocol
uv run python scripts/make_qr.py       # printable QR card per table into ./qr
```

## Limits

- One demo restaurant ("Paseo Kitchen"), which is not a real business. Menu, staff and tables are sample data in `seed/restaurant.json`.
- The analytics history is simulated by `scripts/simulate_night.py`. No figure in this repo comes from a real restaurant.
- Payments are test mode only: Stripe test mode with a test key, otherwise a recorded test payment. No real money moves. Whether ASI:One shows its own payment sheet depends on the ASI:One client; the hosted checkout link is the fallback.
- Table status is exact only when staff and guests register each step in chat. There are no cameras or sensors, and no POS or kitchen-display integration.
- No reservations, takeout or delivery.
- The agents run on one machine with one SQLite database, and must be running for the chats to answer.
- Join codes rotate on every clean, so a printed QR card goes stale; re-run `scripts/make_qr.py` or read the code from the Staff Console.
- The floor map view renders on ASI:One web only; the list view works everywhere.
- Notices to guests appear on their next message unless `PUSH_TO_CHAT=1` (off by default; ASI:One may drop unprompted messages).
- Staff alerts appear on the next console card. Phone pages need an ntfy.sh topic, which anyone who knows the topic name can read.
- Chart and QR images on cards are rendered by quickchart.io and api.qrserver.com from data in the image URL.
- Allergen answers are only as good as the restaurant's menu record.
- The PINs above are demo PINs. A real deployment would need per-person credentials.

## License

MIT. See [`LICENSE`](LICENSE).
