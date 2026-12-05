# TableFlow

Write-up for SJSU Fetch-a-thon 2026.

## 1. What it is

TableFlow is a restaurant floor agent inside the ASI:One chat app. Guests run their meal from one chat, staff run the dining room from another, and a third agent, Floor Watch, checks every table's clock and pages the team when something is overdue.

**Pitch:** a floor manager that keeps a clock on every table, hired through two chats, with no app to install and no cameras.

## 2. The problem and who has it

We built it for the owner or general manager of an independent, walk-in-heavy restaurant, and for the host, server and diner on that floor.

| Who | Sourced fact |
|---|---|
| Owner or manager | In a time study of one casual-dining restaurant (Kimes, Cornell, 2004), the mean visit was 53 minutes, about 14 of them after the check was dropped. |
| Host | In a Toast survey of 850 US adults, 72% said they will wait no more than 30 minutes for a table. |
| Server | In a CDC EHS-Net study of 278 US restaurants (data from 2014-15), 33.3% of servers had received food allergy training. |
| Diner | In a Zonal/CGA survey of over 5,000 British adults (2024), 77% found waiting to receive and settle the bill frustrating, and 64% found being unable to split it frustrating. |

These show where the problem is, not how much TableFlow would help.

## 3. What it does

**A table of four friends**

1. Each scans the table's QR card, which opens the Guest Concierge, and sends the table's 5-character code. Each sees only their own table.
2. One asks "does the pad thai have peanuts?" The reply comes from the kitchen's record: "Not safe: Shrimp Pad Thai contains peanuts".
3. They order from the menu card or in a sentence, mark a dish as shared, and confirm before anything is sent.
4. "Can we get some water" pages the server. When the server taps On my way, the guest's next card says so.
5. One asks for the bill and picks the split (by what each ordered, evenly, or custom percentages) and a tip. The shares add up to the cent.
6. Each pays their own share through the Agent Payment Protocol on a Stripe test checkout. The card is 4242 4242 4242 4242, any future expiry, any CVC. After the last payment the table moves to "needs cleaning" and the team is told. No real money moves.

**The same evening from the staff chat**

1. The host sends `seat Rivera 4`. The console lists the free tables that fit, smallest first; one tap seats the party and assigns the least-loaded server.
2. `floor` shows every table's state, the minutes in it, and which tables free first.
3. Every 30 seconds Floor Watch checks the thresholds: seated 5 minutes with no order, a request open 3, a check waiting 5, a paid table uncleared 4. It messages the Staff Console, which shows the alert and, if an ntfy.sh topic is set, pushes it to staff phones.
4. `86 salmon` marks it sold out on guest menus, and an order containing it is refused.
5. `clean T5` makes the paid table available with a new join code, and the console proposes the waiting party that fits it best. One tap seats them.

## 4. Who would hire it, and for what job

**Job description.** Keep a clock on every table and speak only when a threshold passes. Quote waits as a range. Seat each party at the smallest table that fits. Offer a cleaned table to the best-fit waiting party. Answer allergen questions from the record or say it cannot. Split and collect the bill. Report on its own work.

**Scorecard.** The manager's `stats` card shows parties and covers; net sales, per cover and per available seat-hour; median table turn; seat utilization; wait for a table; the share of wait quotes that held; parties that left the waitlist; how fast requests were answered, per server too; timer alerts; and median minutes per stage of a visit, naming the slowest controllable stage. The `staffing` card gives servers needed per hour for each weekday.

The history behind these cards in the demo is simulated (`scripts/simulate_night.py`). It is not evidence from a real restaurant. Section 5 is a model of what the product could be worth, with every assumption stated; it is not a measured result.

## 5. Business case

**Who pays, and how much.** The buyer is an independent restaurant. There were 412,498 independent restaurant locations in the US at the end of 2025, about six in ten of all restaurant locations ([Technomic via Nation's Restaurant News, 2026](https://www.nrn.com/independent-restaurants/the-independent-restaurant-sector-shrunk-by-2-3-in-2025)). Restaurants already pay monthly for parts of this job: Waitwhile from $31 to $69 a month, Toast Tables from $50 to $199 a month (on top of Toast's POS), and Yelp Guest Manager from $129 to $349 a month ([Waitwhile](https://waitwhile.com/pricing/), [Toast](https://pos.toasttab.com/blog/on-the-line/reservation-apps), [Yelp](https://business.yelp.com/restaurants/yelp-restaurants-pricing/)). Those tools run the waitlist; none times every table or covers the guest at the table. We would charge a flat **$99 a month per location**, with nothing to install: no tablets, no cameras, no POS required.

**What it is worth to one restaurant (a model, not a result).** A restaurant only earns more from faster tables when people are waiting for them, so the model counts only the busy hours.

| Input | Value | Where it comes from |
|---|---|---|
| Tables | 12 | the demo restaurant |
| Visit length | 53 min | Kimes (2004), one casual-dining restaurant |
| Minutes saved per visit | 4 | assumption: under a third of the 14 minutes Kimes found after the check is dropped |
| Hours a night with a waitlist | 3 | assumption |
| Busy nights a week | 4 | assumption |
| Guests per party, spend per guest | 2.5, $25 | assumption |

In 3 hours a table turns 180 ÷ 53 = 3.40 times; at 49 minutes it turns 3.67 times. Across 12 tables that is about 3.3 more parties on a busy night, or about $208 in sales. Over 4 nights a week and 50 weeks, that is about **$41,000 a year in added sales**, against **$1,188 a year** for TableFlow. If only 1 minute were saved, the same model gives about $10,000 a year, still about 8 times the price.

The model leaves out things that also have value but are harder to price: walk-ins who leave instead of waiting (in a Toast survey, 72% of US adults will wait no more than 30 minutes), requests answered faster, sold-out dishes refused before the kitchen starts them, and allergen answers that never guess.

**Revenue for TableFlow (a scenario).** At $99 a month, 1% of independent US locations (about 4,100) would be about $4.9 million a year in recurring revenue; 5% would be about $24.5 million.

**How we would prove it.** One real service in one restaurant, measuring the stage times TableFlow already logs (seated to order, check to paid, paid to clean) for two weeks before and two weeks after. If check-to-clean time does not drop, the model above is wrong, and the logs will show it.

## 6. How it compares with the usual ways

Every "leaves open" cell except the last is our inference, not an audit.

| Usual way | Covers | Leaves open |
|---|---|---|
| Paper list and walking the floor | Waitlist and table status | Nothing is timed or logged |
| POS table statuses | A status per table | Updated by hand; no page when a table stalls |
| Reservation and waitlist apps | Booking, waitlist, seating | Nothing at the table: server calls, sold-out items, allergens |
| QR order-and-pay apps | Menu, order, payment | The staff side: timers, waitlist, cleaning handoff |
| Camera monitoring | Table status with nobody tapping | Cameras to install; no guest channel |
| TableFlow | Guest and staff sides, timers, alerts | Exact only when each step is registered; no POS link |

## 7. How it is built on Fetch.ai

| Piece | File | Use |
|---|---|---|
| Agent Chat Protocol | `agents/guest_agent.py`, `agents/staff_agent.py` | Both public agents acknowledge every message and always answer. |
| ASI Interactive Cards | `agents/common.py`, `agents/guest_logic.py`, `agents/staff_logic.py` | Custom, form, review and carousel cards, each sent with a complete text answer. An unexpected failure is text only. A declined or failed Payment Protocol exchange is text only; the built-in test payment answers with a card. |
| Agent Payment Protocol | `agents/payments.py` | The Guest Concierge is the seller, in Stripe test mode. It sends `RequestPayment` for the share stored in the database. On `CommitPayment` it verifies server-side with Stripe that the guest's session is paid for the amount due, then sends `CompletePayment`; otherwise `CancelPayment`. A repeated commit is recorded once (idempotent). Live keys are refused. Both test keys are in `.env` for this demo, so Pay sends that `RequestPayment`. No real money moves. |
| Three uAgents, typed messages | `agents/messages.py`, `agents/floor_watch.py` | `FloorEvent` to the Staff Console, `GuestNotice` back. Receivers check the sender's address. |
| Agentverse mailbox | `run.py` | The two public agents run locally, each with a mailbox. |
| ASI:One model | `core/llm.py` | `asi1-mini` only classifies a seated guest's free text when no rule matches. Money (`core/billing.py`), allergens (`core/menu.py`) and table state (`core/floor.py`) are deterministic code. |

## 8. Safety and error handling a judge can try

- **Allergens never guess.** "What's in the chef's special?" returns "can't confirm" and offers to call staff.
- **Limits.** Tips are capped at 30%. Custom split percentages must add up to 100, and the split locks once anyone has paid. One order takes at most 12 dishes and 10 of any one. A guest can hold 3 open routine requests.
- **Payment.** A share is recorded only if the Stripe session belongs to that guest, is paid, and matches the amount due. A declined payment leaves the share due.
- **Roles and sign-in.** As host (`login PASEO 2002`), `stats` is refused. Five wrong PINs lock that chat for 5 minutes; a session expires after 12 hours.

## 9. Limits

- One demo restaurant, "Paseo Kitchen", which is not a real business.
- The analytics history is simulated.
- Payments are test mode only. This demo has both Stripe test keys, so the guest pays through the Agent Payment Protocol. No real money moves.
- Staff must tap a few actions (order taken, served, cleaned), and the data is only as exact as those taps.
- Floor Watch is not listed on Agentverse.
- No reservations, table combining, kitchen display or POS link.

## 10. What is next

1. Run one real service in one independent restaurant and compare the logged times with the simulated ones.
2. Read orders and payments from a POS so staff tap less.
3. Reservations, with a deposit for large parties through the Payment Protocol.

## 11. Try it

Staff Console (the first line is the demo manager sign-in):

```
login PASEO 9001
seat Rivera 4
floor
T5
requests
86 salmon
stats
staffing
```

Guest Concierge. The join code is on the table's card (`T5`) in the Staff Console; it changes after every clean.

```
how long is the wait for 4?
join <code>
does the pad thai have peanuts?
I'll have the burger and a lemonade
can we get some water
can we get the bill
```

Stripe test card: 4242 4242 4242 4242, any future expiry, any CVC.

**Links**

- Repository: https://github.com/ThilakShekharShriyan/tableflow
- Demo video: https://www.loom.com/share/1ee9a292e82e4eb2866a0e52ccff423f
- Guest Concierge on Agentverse: https://agentverse.ai/agents/details/agent1qdefm4gzgvlv83aywv43zfr8pl07dkcgfny3rlqu3waqtul7pne2yld057m/profile
- Staff Console on Agentverse: https://agentverse.ai/agents/details/agent1qd0w5um39hz2xy8v6rcuyhd7r0ldku9aczq7xw7uhrqqd5kzzaegq2pq62s/profile
- ASI:One shared chat, guest: _add link_
- ASI:One shared chat, staff: _add link_
