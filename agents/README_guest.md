![tag:innovationlab](https://img.shields.io/badge/innovationlab-3D8BD3)
![tag:hackathon](https://img.shields.io/badge/hackathon-5F43F1)

# Paseo Kitchen · Guest Concierge

Restaurant guest assistant for dining in at Paseo Kitchen: join the restaurant waitlist and get a wait time, join your table by QR code, run an allergen check on any dish, see the restaurant menu, order food, call the waiter, split the bill and pay the bill, all in this chat.

**What it does**
- Restaurant waitlist: quotes a wait time as a range for your party size, shows your place in line, and tells you when your table is ready
- Join table: send the 5-character code from your table's QR card; several people can join the same table
- Allergen check: answers from the kitchen's ingredient record for each dish. If the record is missing it says it cannot confirm and offers to call staff. It never guesses.
- Restaurant menu: filtered by the allergens and diets you pick; sold-out dishes are marked
- Order food: pick dishes, add a note for the kitchen, confirm, then follow the order status on your table card
- Call the waiter: water, cutlery, ready to order, the check, or a problem. You see when someone is on the way.
- Split the bill: evenly, by what each person ordered, or by custom percentages, with a tip from 0 to 30%
- Pay the bill: each person pays their own share through the Fetch.ai Agent Payment Protocol, in test mode only

**Try these first (no table code needed)**

| You send | You get back |
|---|---|
| `how long is the wait for 4?` | The current wait range for a party of 4, or "we can seat you right away", and a form to join the waitlist |
| `waitlist` | A form for name and party size, then your position in line and estimated wait |
| `hi` | A welcome card with a field for your table code and a waitlist button |

**At a table**

The table code is on the QR card on your table. It changes every time the table is cleaned, so there is no fixed code to try. If you are testing, sign in to the Paseo Kitchen Staff Console, seat a party, and open the table: the console shows that table's current code and QR.

| You send | You get back |
|---|---|
| `join <code>` | Your table card: who is at the table, your server, order status, and buttons for menu, staff, allergies and bill |
| `does the pad thai have peanuts?` | "Shrimp Pad Thai contains peanuts", the ingredient list, allergens on record, and a button to ask staff to confirm |
| `I'll have the burger and a lemonade` | An order summary with the subtotal to confirm before it goes to the kitchen |
| `can we get some water` | "Your server has been paged", then "on the way" once staff acknowledge |
| `can we get the bill` | The itemised bill with split and tip choices, then your own share to pay |

**Who it is for**: people eating at Paseo Kitchen, at a table or waiting for one. Restaurant staff use the separate Paseo Kitchen Staff Console agent.

**Limits**
- One demo restaurant. Paseo Kitchen is not a real business and its menu is sample data.
- Payments are test mode only (a Stripe test-mode checkout when the restaurant has set one up, otherwise a recorded test payment). No real money moves.
- Menu, ordering, staff calls and the bill work only after you join a table. Before that you can ask for a wait time and join the waitlist.
- Allergen answers are only as good as the kitchen's record. For a severe allergy, confirm with staff.
- You see only your own table. No reservations, delivery or takeout.
- Updates from staff appear the next time you send a message or tap a button.
