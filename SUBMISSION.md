# Submission checklist

The steps that are left and that only the owner can do, in order. Total: about 3.5 to 4.5 hours.

Rules for every piece of text below: the analytics history is simulated, payments are Stripe test mode, and nothing promises a restaurant more revenue. Keep it that way if you edit.

| # | Step | Time |
|---|---|---|
| 1 | Final checks and start the agents | 15 min |
| 2 | Agentverse profile for each agent | 20 min |
| 3 | About 10 real chats per agent | 30 min |
| 4 | Record the demo video | 90 to 120 min |
| 5 | Create the ASI:One shared-chat link | 5 min |
| 6 | Screenshots and the four README links | 15 min |
| 7 | Publish the GitHub repo | 15 min |
| 8 | Devpost | 20 min |
| 9 | ASI:One Submission Agent | 10 min |

## 1. Final checks and start the agents (15 min)

- [ ] `uv run pytest` passes.
- [ ] `.env` has the three seeds, `NTFY_TOPIC`, and `STRIPE_SECRET_KEY` set to a key that starts with `sk_test_`, and `STRIPE_PUBLISHABLE_KEY` set to the matching `pk_test_` key. A live key (`sk_live_`) must never be used here; the agent refuses one. On start, the Guest Concierge log should say "Payments: Stripe test mode via the Agent Payment Protocol".
- [ ] Subscribe to the ntfy topic in the ntfy app on the phone you will film.
- [ ] `uv run python scripts/simulate_night.py` has been run once, so `stats` and `staffing` have data.
- [ ] `uv run python run.py` is running, and both public agents show as connected (Mailbox) in Agentverse. Leave it running until judging ends. An agent that fails to answer is not retried in that ASI:One session.

## 2. Agentverse profile for each agent (20 min)

Do this before the chats in step 3, and well before judging: search re-indexing is not instant.

**Guest Concierge**

- [ ] Handle: `tableflow-guest` (if it is taken, pick another of 20 characters or fewer and use it everywhere below)
- [ ] Avatar: upload a custom image. A simple plate or table icon on a solid colour is enough. Do not leave the default.
- [ ] README: confirm the profile shows the current `agents/README_guest.md` (it is published when the agent starts).
- [ ] Discovery keywords (10):
  1. restaurant waitlist
  2. wait time
  3. join table
  4. QR code
  5. allergen check
  6. restaurant menu
  7. order food
  8. call the waiter
  9. split the bill
  10. pay the bill

**Staff Console**

- [ ] Handle: `tableflow-staff`
- [ ] Avatar: a different custom image from the guest agent, so the two are easy to tell apart in a chat list.
- [ ] README: confirm the profile shows the current `agents/README_staff.md`.
- [ ] Discovery keywords (10):
  1. restaurant table management
  2. table status
  3. seat a party
  4. waitlist management
  5. service requests
  6. menu availability
  7. table turn time
  8. restaurant analytics
  9. staffing plan
  10. floor team

Every keyword above appears word for word in that agent's README, which is what Agentverse asks for.

- [ ] If Agentverse offers generated tests on the agent's Testing tab, run them once for each agent and read the failures. A "Readme mismatch" means the README promises something the agent did not do: correct the README so it matches the agent.

## 3. About 10 real chats per agent (30 min)

Agentverse counts interactions, and an agent with fewer than about 10 ranks lower. Use ASI:One, start a new chat each time, and address the agent by its handle. Finish each chat; do not abandon it half way.

Staff Console, 10 chats, each starting with `login PASEO 9001` unless noted:

1. `floor`
2. `seat Rivera 4`, then tap Seat on the first table
3. `seat Okafor 2`, then seat them
4. open a table (`T5`), tap Show QR / code
5. `requests`
6. `86 salmon`, confirm, then `back salmon`
7. `stats`, then tap 7 days
8. `staffing`, pick another day
9. `login PASEO 2002` (host), then `stats` to see the role refusal, then `waitlist`
10. `login PASEO 3003` (server), then `requests`, then `logout`

Guest Concierge, 10 chats:

1. `hi`
2. `how long is the wait for 4?`
3. `how long is the wait for 2?`, then fill in the waitlist form
4. `waitlist`, join, then tap Leave the waitlist
5. `join <code>` with a code from the console, then `menu`
6. joined: `does the pad thai have peanuts?`
7. joined: `what's in the chef's special?` (answers "can't confirm")
8. joined: `I'll have the burger and a lemonade`, confirm
9. joined: `can we get some water`
10. joined: `can we get the bill`, split, pay with the Stripe test card `4242 4242 4242 4242`, any future expiry, any CVC. If no payment sheet appears, send `pay link`, pay on the page it gives, then send `paid`.

After the chats, clear and clean any tables you left occupied so the floor is tidy for filming.

## 4. Demo video, 3 to 5 minutes (90 to 120 min)

Target length 4:15. Record at 1080p with two ASI:One windows side by side: guest on the left, staff on the right. Collapse the ASI:One sidebar in both windows so no account name or other chats are on screen. Film the phone separately for the page shot, or hold it up to the camera.

Before recording: tables all free, one party ("Okafor", 4) already on the waitlist, staff signed in as manager, the guest chat open and empty, ntfy app open on the phone. Record the story in as few takes as you can. If you cut out a wait, put "wait cut" on screen.

| Time | On screen | Say |
|---|---|---|
| 0:00 to 0:10 | Both chats already open, the staff floor card visible | "This is TableFlow. Two chats run a restaurant floor: one for guests, one for staff. No app, no cameras, no hardware." |
| 0:10 to 0:25 | Staff: `seat Rivera 4`, tap Seat at the best-fit table. Open the table, tap Show QR / code | "It is for the owner of a walk-in restaurant who cannot watch every table. The host seats a party. Each table has a QR and a code that changes after every clean." |
| 0:25 to 0:45 | Guest: scan the QR with a phone (or type `join <code>`). Table card appears | "The guest scans the code and is at their table. They only ever see their own table." |
| 0:45 to 1:05 | Guest: `does the pad thai have peanuts?` Then `what's in the chef's special?` | "Allergen answers come from the kitchen's record, never from a language model. Where the record is missing, it says it cannot confirm and offers to call staff." |
| 1:05 to 1:25 | Guest: `I'll have the burger and a lemonade`, add a note, Send to kitchen. Guest home card shows the order status | "They order, add a note, and confirm. The order status stays on their card." |
| 1:25 to 1:45 | Guest: `I'll have the salmon`, and stop at the "Confirm your order" card. Staff: `86 salmon`, confirm. Guest: tap Send to kitchen; the reply is "Just sold out: Grilled Salmon. Nothing was ordered" and the menu now shows it as sold out | "The kitchen runs out of salmon. Staff mark it out and guests see it at once. An order that was already waiting to be confirmed is refused, and nothing is ordered." |
| 1:45 to 2:10 | Guest: `can we get some water`. Phone buzzes with the page. Staff: `requests`, tap On my way. Guest card shows "on the way" | "The guest asks for water. The server's phone is paged, the server taps on my way, and the guest sees it." |
| 2:10 to 2:30 | Staff home card with a red Floor Watch flag; the phone shows the page arriving. (Prepare this: leave a second seated table with no order for 5 minutes before filming, or cut the wait and label it.) | "A third agent, Floor Watch, checks every table's clock every 30 seconds. This table has had no waiter for 5 minutes, so it pages the team by itself." |
| 2:30 to 3:00 | Guest: `can we get the bill`, choose "Each pays what they ordered", tip 18%, Split the bill, tap Pay. The Stripe test checkout appears. Pay with 4242 4242 4242 4242, any future expiry, any CVC. If the sheet does not appear, type `pay link`, pay on that page, then type `paid`. | "The bill splits by item, evenly, or by custom percentages, and the shares add up to the cent. Each guest pays their own share through the Agent Payment Protocol on a Stripe test checkout. No real money moves." |
| 3:00 to 3:20 | Staff: table shows Needs cleaning, phone page "needs clearing". `clean T5`. Card: "Seat the next party at T5?" Tap Seat | "When the last share is paid the table goes to cleaning and the team is told. One tap when it is clean, and TableFlow proposes the waiting party that fits it best." |
| 3:20 to 3:45 | Staff: `stats`, scroll slowly. Then `staffing` | "The manager gets turn time, seat utilization, how fast requests were answered, how accurate the wait quotes were, and a staffing plan by hour. The history you see here is simulated; live activity is logged the same way." |
| 3:45 to 4:05 | The architecture diagram from the README | "Three agents on Agentverse. Guest Concierge and Staff Console speak the Chat Protocol with Interactive Cards. They exchange typed messages with Floor Watch. Payment uses the Payment Protocol. An ASI:One model reads free text, and only that." |
| 4:05 to 4:15 | The Limits section of the README | "Limits: one demo restaurant, simulated history, test payments, and no POS integration yet. The data is only as good as the taps. Thank you." |

Checks before uploading:

- [ ] The product is on screen within the first 10 seconds.
- [ ] Length is between 3:00 and 5:00.
- [ ] No account name, email, avatar or other chats visible in any frame. No `.env`, terminal with keys, or ntfy topic name visible.
- [ ] Upload (YouTube unlisted or public) and copy the link.

### 30-second pitch

"A walk-in restaurant loses time in the gaps nobody is watching: the table that sat down five minutes ago and has not ordered, the check that is waiting, the table that is paid but not cleared while people queue at the door. TableFlow is a floor manager that never looks away. Guests scan a code and order, call the server and pay from an ASI:One chat. Staff see every table's clock in another chat, and a third agent pages them the moment something is overdue. No app, no cameras, no hardware. The manager gets turn time, response time and a staffing plan from data the service produces by itself. Today it runs one demo restaurant with simulated history and test payments; the next step is one real service in one real restaurant."

## 5. ASI:One shared-chat link (5 min)

- [ ] In ASI:One, open a clean chat that shows the main flow. The best one is a single guest chat that goes join, allergen question, order, water, bill, pay. Record a fresh one if the chats from step 3 are messy.
- [ ] Use the chat's Share option to create a public link, open it in a private browser window to confirm it loads without signing in, and copy it.
- [ ] Check the shared page shows no personal details.

## 6. Screenshots and README links (15 min)

- [ ] Take the four screenshots listed in `docs/README.md` (sidebar collapsed), save them in `docs/`, and paste the image lines into the README's Demo section.
- [ ] Replace each `_add link_` in the README's Demo section: demo video, ASI:One shared chat, and the two Agentverse profile links. Search the README for `_add` to be sure none are left.

## 7. Publish the GitHub repo (15 min)

- [ ] Confirm `.env`, `tableflow.db*`, `qr/`, `screenshots/` and `research/` are not staged (`git status` after `git add -A` should not list them).
- [ ] Search what is staged for `sk_` and for your own name or email before the first commit.
- [ ] Push, set the repo to public, and open it in a private window. The two badges must be the first two lines of the README, and the agent names and addresses must be visible.

## 8. Devpost (20 min)

Paste the text below. Add the video link, the repo link, the ASI:One shared-chat link and both Agentverse profile links.

**Title**

TableFlow

**Tagline**

A floor manager that never looks away: guests and staff run a restaurant's tables from two ASI:One chats.

**What it does**

TableFlow is three agents for a walk-in restaurant.

The Guest Concierge is the guest's chat. A guest scans the QR on their table and from then on can check allergens against the kitchen's record, see the menu, order with a note, call the server, split the bill evenly, by item or by custom percentages, and pay their own share. A guest who is waiting can ask for the wait for their party size and join the waitlist.

The Staff Console is the team's chat, behind a PIN, with manager, host and server roles. It shows every table's status and a timer, ranks tables for a new party, runs the waitlist, queues guest requests, marks menu items out, and gives the manager analytics and a staffing plan.

Floor Watch has no chat. Every 30 seconds it checks each table's clock and pages the team when a party has sat 5 minutes without ordering, a request has gone 3 minutes unanswered, a check has waited 5 minutes, or a paid table has gone 4 minutes uncleared.

When the last share of a bill is paid the table goes to cleaning. When staff mark it clean, TableFlow proposes the waiting party that fits it best.

It gives a restaurant the alerts of a camera-based table monitor without cameras, because every state change is registered in chat.

What is real and what is not: there is one demo restaurant, the two weeks of analytics history are simulated, and payments run in Stripe test mode, so no real money moves. We do not claim a revenue result.

**How we built it**

Python and uAgents. Three agents run as separate processes and register on Agentverse; the two public ones use mailboxes and the Agent Chat Protocol, so the whole workflow happens inside ASI:One with no custom frontend.

Every reply is an ASI:One Interactive Card (custom, form, review and carousel cards, and a resource picker for the floor map) sent together with a complete text answer, so the agent still works where a card does not render. Card clicks are parsed whether they arrive as JSON or as a sentence written by the ASI:One planner.

The agents talk to each other with typed messages: guest events and timer breaches go to the Staff Console, which pages staff phones through ntfy.sh; notices go back to the guest. Guests pay their share through the Agent Payment Protocol with Stripe in test mode when both test keys are set. Without those keys the same Pay button records a built-in test payment and no protocol message is sent.

All state is one SQLite database with an event log. The table is a state machine. Wait quotes come from a queue simulation over predicted table-free times, seating picks the smallest table that fits, and bill shares use largest-remainder rounding so they add up to the cent. Analytics are queries over the event log.

The ASI:One model is used for one thing: classifying free text from a seated guest when no rule matches. Allergen answers are a lookup in the menu record, and where the record is empty the agent says it cannot confirm.

The behaviour of both chat agents lives in plain functions with no agent imports, covered by a test suite that plays a full evening through both agents and checks that a guest card never mentions another table.

**Challenges we ran into**

- Card clicks reach an agent in two forms, raw JSON or planner-written prose, depending on how the user addressed it. We parse both and give every button a self-describing action name.
- ASI:One may not show a message the agent sends unprompted, so we could not rely on pushing "your server is on the way" into the guest's chat. State lives in the database and the guest's next card always reflects it; phone paging covers the staff side.
- Several agents on one port cannot each connect an Agentverse mailbox, so each agent is its own process.
- Guest privacy: the guest module has no access to floor-wide queries, and a test asserts it.
- Join codes rotate on every clean so that a previous party cannot rejoin, which means a printed QR card goes stale. For now staff read the code from the console.

**What's next**

- Run one real service in one independent restaurant and compare the logged times with the simulated ones.
- Read orders and payments from a POS so staff tap less.
- Reservations and a deposit for large parties through the Payment Protocol.
- More than one restaurant per deployment, with per-person staff credentials.
- Pricing is a proposal, not validated: a flat monthly fee per restaurant with no per-cover charge.

## 9. ASI:One Submission Agent (10 min)

- [ ] Open the ASI:One Submission Agent named in the hackpack and follow its prompts.
- [ ] Have these ready to paste: the ASI:One shared-chat link from step 5, the Agentverse profile link of each agent, the GitHub repo link, the video link, and the Devpost link.
- [ ] Keep the confirmation it returns (screenshot it).
- [ ] Leave `run.py` running until judging is over.
