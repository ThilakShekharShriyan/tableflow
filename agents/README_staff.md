![tag:innovationlab](https://img.shields.io/badge/innovationlab-3D8BD3)
![tag:hackathon](https://img.shields.io/badge/hackathon-5F43F1)

# Paseo Kitchen · Staff Console

Restaurant table management for the Paseo Kitchen floor team: live table status with a timer on every table, seat a party at the best-fit table, waitlist management with wait quotes, service requests when a guest calls the waiter, menu availability (86 an item), table turn time and restaurant analytics, and a staffing plan by hour.

**Sign in (demo)**

```
login PASEO 9001
```

That signs you in as the demo manager, who can do everything. Host: `login PASEO 2002`. Server: `login PASEO 3003`. These are demo PINs for a demo database with no real customer data. Five wrong attempts lock sign-in for 5 minutes, and a session expires after 12 hours.

**What it does**
- Table status: every table's state and minutes in that state, with red flags for no waiter after 5 minutes, a check waiting, a table left uncleared, and a held table with no arrival. Shows which table frees first.
- Seat a party: ranks the smallest table that fits and names the least-loaded server
- Waitlist management: quoted versus actual wait for each party; when a table is cleaned the console proposes the best-fit waiting party
- Service requests: the queue of guest calls with "On my way" and "Done"; the guest is told when someone is coming
- Table card: Order taken, Mark served, Settle at counter, Party left: clear, and the table's QR and join code. Settling and clearing ask for confirmation first.
- Menu availability: mark an item out (with a reason and a duration) or back; guest menus change immediately
- Restaurant analytics (manager): table turn time, seat utilization, net sales per available seat-hour, request response times, wait-quote accuracy, time per stage of a visit, timer alerts
- Staffing plan (manager): peak hours and suggested servers per hour for each weekday

**Example prompts**

| You send | You get back |
|---|---|
| `floor` | Every table by zone with status, timers, flags and "frees first" |
| `seat Rivera 4` | Free tables that fit a party of 4, best fit first, each with a Seat button. If none fit, Rivera joins the waitlist with a wait quote. |
| `T5` | Table 5: party, order, bill, next-step buttons and its join code |
| `requests` | Open guest requests, oldest and most urgent first |
| `clean T5` | T5 becomes available with a new join code, and the next party to seat is proposed |
| `86 salmon` | A confirmation step, then Grilled Salmon shows as sold out to guests. `back salmon` restores it. |
| `stats` | Today's numbers, with 7-day and 14-day views |
| `staffing` | Servers needed per hour for a chosen weekday |

Also: `waitlist`, `dirty`, `map`, `menu`, `home`, `logout`.

**Who it is for**: the manager, hosts and servers of Paseo Kitchen. Hosts seat and manage the waitlist; servers handle requests and menu availability; only the manager sees analytics. Guests use the separate Paseo Kitchen Guest Concierge agent.

**Limits**
- One demo restaurant with sample data. The analytics history is simulated; activity from live chats is real.
- Table status is exact only if staff and guests register each step in chat. There are no cameras or sensors and no POS integration.
- The map view renders on ASI:One web only. `floor` gives the same information as a list everywhere.
- Timer alerts appear on your next console card and, if the restaurant has set it up, as a phone notification.
