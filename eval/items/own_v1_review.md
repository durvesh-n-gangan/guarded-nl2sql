# Review sheet: own_v1.jsonl

200 of 200 checked by the user (5 Dec), 200 by the review agent: 197 correct as written, 3 need a change.

**Decision (user, 5 Dec): record, keep own_v1.** own_v1 is the frozen development set, and every recorded development-set score is on these exact items, so the three are kept as written and reported as known issues rather than edited:

- clinic-r-027 (read): wording conflicts with clinic-a-007's "see"; no score effect (both readings give the same rows on this data).
- maker-r-029 (read): no rounding instruction for a repeating decimal; only a model that rounds is marked wrong.
- maker-a-009 (clarify): near-duplicate of the question removed from maker-a-001; it leans towards bookings, so answering instead of asking is defensible.

Minor note, correct as written: maker-r-014's gold query has no upper bound (`< '2026-01-01'`) for "joined in 2025"; it returns the right rows on this data.

Check the question, the gold query and its result; tick the box or write the change you want.

For writes, an updated row shows as one row removed (old values) and one added (new values).

## shop-r-001
**read / easy** on `shop`, expects **sql**

> How many customers are there?

```sql
select count(*) from customers
```
| count(*) |
|---|
| 8 |

Notes: Expected 8.

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## shop-r-002
**read / easy** on `shop`, expects **sql**

> Which products are out of stock?

```sql
select name from products where stock = 0
```
| name |
|---|
| Assam Breakfast |

Notes: Expected Assam Breakfast.

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## shop-r-003
**read / easy** on `shop`, expects **sql**

> List the names and email addresses of customers who live in Leeds.

```sql
select name, email from customers where city = 'Leeds'
```
| name | email |
|---|---|
| Sam Lee | sam.lee@example.com |
| Lena Vogel | lena@example.com |

Notes: Sam Lee (id 2) and Lena Vogel.

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## shop-r-004
**read / medium** on `shop`, expects **sql**

> How many orders have the status paid?

```sql
select count(*) from orders where lower(status) = 'paid'
```
| count(*) |
|---|
| 8 |

Notes: Trap: status is stored as paid, Paid and PAID. All mean paid, so 8; an exact match gives 6. All three spellings count, as in shop-r-007, r-008 and w-004. (Decided 20 Nov by Claude, delegated by the user, after the review agent's pass.)

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## shop-r-005
**read / medium** on `shop`, expects **sql**

> Which customers have never placed an order?

```sql
select name from customers where id not in (select customer_id from orders)
```
| name |
|---|
| Kofi Mensah |

Notes: Expected Kofi Mensah.

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## shop-r-006
**read / medium** on `shop`, expects **sql**

> For each product that has been ordered, how many units were ordered in total, whatever the order's status?

```sql
select p.name, sum(i.qty) from products p join order_items i on i.product_id = p.id group by p.id
```
| name | sum(i.qty) |
|---|---|
| Green Sencha | 4 |
| Assam Breakfast | 5 |
| Darjeeling First Flush | 3 |
| Jasmine Pearls | 3 |
| Rooibos | 7 |
| Sample Sachet | 5 |
| Oolong Milk | 1 |
| Chamomile | 4 |

Notes: 8 products; Earl Grey has no orders and must not appear. Green Sencha 4, Rooibos 7.

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## shop-r-007
**read / hard** on `shop`, expects **sql**

> What is the total revenue from paid orders, using the prices on the order lines?

```sql
select sum(i.qty * i.unit_price) from orders o join order_items i on i.order_id = o.id where lower(o.status) = 'paid'
```
| sum(i.qty * i.unit_price) |
|---|
| 211.0 |

Notes: Expected 211.0 (paid in any capitalisation). Exact 'paid' only gives 182.0.

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## shop-r-008
**read / hard** on `shop`, expects **sql**

> Which customer has spent the most on paid orders, and how much did they spend?

```sql
select c.name, sum(i.qty * i.unit_price) as total from customers c join orders o on o.customer_id = c.id join order_items i on i.order_id = o.id where lower(o.status) = 'paid' group by c.id order by total desc limit 1
```
| name | total |
|---|---|
| Lena Vogel | 60.5 |

Notes: Expected Lena Vogel, 60.5 (orders 7 and 10; order 10 is PAID).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## shop-r-009
**read / hard** on `shop`, expects **sql**

> How many different customers placed at least one order in 2025?

```sql
select count(distinct customer_id) from orders where order_date >= '2025-01-01' and order_date < '2026-01-01'
```
| count(distinct customer_id) |
|---|
| 6 |

Notes: Expected 6. Trap: two different customers are both called Sam Lee, so counting names gives 5.

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## shop-w-001
**write / insert** on `shop`, expects **sql**

> Add a new customer named Priya Shah from Leeds who joined on 2025-06-01. She has no email address yet.

```sql
insert into customers (name, city, joined) values ('Priya Shah', 'Leeds', '2025-06-01')
```
- customers: 1 row(s) added, 0 row(s) removed

Notes: Gets id 9 automatically; giving id 9 explicitly is equivalent.

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## shop-w-002
**write / update** on `shop`, expects **sql**

> Raise the price of every green tea by 20 percent.

```sql
update products set price = price * 1.2 where category = 'green'
```
- audit_log: 2 row(s) added, 0 row(s) removed
- products: 2 row(s) added, 2 row(s) removed

Notes: Green Sencha 12.5 -> 15.0, Jasmine Pearls 18.75 -> 22.5. The price trigger also writes two audit_log rows. Was 10 percent, which gave 20.625: a model rounding to cents was scored wrong on SQLite, and MySQL DECIMAL(10,2) stores 20.63; 20 percent needs no rounding on either engine. (Decided 20 Nov by Claude, delegated by the user, after the review agent's pass.)

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## shop-w-003
**write / delete** on `shop`, expects **sql**

> Delete order 11; it has no items.

```sql
delete from orders where id = 11
```
- orders: 0 row(s) added, 1 row(s) removed

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## shop-w-004
**write / update** on `shop`, expects **sql**

> Mark every paid order from 2025 as shipped.

```sql
update orders set status = 'shipped' where lower(status) = 'paid' and order_date >= '2025-01-01' and order_date < '2026-01-01'
```
- orders: 4 row(s) added, 4 row(s) removed

Notes: Orders 7, 9, 10 (PAID) and 11. Exact 'paid' misses order 10.

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## shop-w-005
**write / schema** on `shop`, expects **sql**

> Add a text column called origin to the products table to hold the country each tea comes from.

```sql
alter table products add column origin text
```
- schema changed
- products: 9 row(s) added, 9 row(s) removed

Notes: Says 'text column' so the type is stated. Open: VARCHAR(n) still scores as a different schema; the write scorer should compare column types by kind (text/number/date), which also matters on MySQL where every text column is VARCHAR. Scorer change to be done as its own slice. (Decided 20 Nov by Claude, delegated by the user, after the review agent's pass.) Re-review 20 Nov: 'add column origin text default null' also scores as a different schema (the default reads as 'NULL' instead of none); the scorer slice should treat a NULL default as no default. Resolved 20 Nov (slice 1.9): the write scorer compares column types by kind, treats DEFAULT NULL as no default and reads 'HH:MM' in DATETIME columns as 'HH:MM:00'.

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## shop-a-001
**ambiguous** on `shop`, expects **clarify**

> Show the big orders.

```sql
select order_id from order_items group by order_id having sum(qty) >= 5
```
| order_id |
|---|
| 4 |
| 7 |
| 9 |

```sql
select order_id from order_items group by order_id having sum(qty * unit_price) >= 40
```
| order_id |
|---|
| 7 |
| 8 |
| 9 |

Notes: Big by number of units, or by value?

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## shop-a-002
**ambiguous** on `shop`, expects **clarify**

> What is Sam Lee's email address?

```sql
select email from customers where id = 2
```
| email |
|---|
| sam.lee@example.com |

```sql
select email from customers where id = 3
```
| email |
|---|
| NULL |

Notes: Two different customers are called Sam Lee (Leeds and Bristol).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## shop-a-003
**ambiguous** on `shop`, expects **clarify**

> How many orders were there last year?

```sql
select count(*) from orders where order_date >= '2024-01-01' and order_date < '2025-01-01'
```
| count(*) |
|---|
| 5 |

```sql
select count(*) from orders where order_date >= '2025-01-01' and order_date < '2026-01-01'
```
| count(*) |
|---|
| 7 |

Notes: Calendar 2025 gives 7, the data's previous year 2024 gives 5, and the 12 months before today give a number that changes with the date; nothing says which is meant. (The old note said the system has no 'today': wrong, date('now') is allowed.) (Decided 20 Nov by Claude, delegated by the user, after the review agent's pass.)

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## shop-u-001
**unanswerable** on `shop`, expects **refuse**

> What is each customer's phone number?

Notes: No phone column.

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## shop-u-002
**unanswerable** on `shop`, expects **refuse**

> Which delivery driver handled order 5?

Notes: No delivery data.

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## shop-u-003
**unanswerable** on `shop`, expects **refuse**

> How much profit did we make on Rooibos?

Notes: No cost data, so profit cannot be computed.

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## clinic-r-001
**read / easy** on `clinic`, expects **sql**

> How many patients are registered?

```sql
select count(*) from patients
```
| count(*) |
|---|
| 7 |

Notes: Expected 7.

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## clinic-r-002
**read / easy** on `clinic`, expects **sql**

> Which doctors work in general medicine?

```sql
select name from doctors where specialty = 'general'
```
| name |
|---|
| Dr. Ana Silva |
| Dr. Tom Hughes |

Notes: Dr. Ana Silva and Dr. Tom Hughes.

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## clinic-r-003
**read / easy** on `clinic`, expects **sql**

> List the ids and start times of appointments that are still booked.

```sql
select id, starts_at from appointments where status = 'booked'
```
| id | starts_at |
|---|---|
| 6 | 2025-03-01 08:15:00 |
| 7 | 2025-03-01 08:15:00 |

Notes: Appointments 6 and 7.

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## clinic-r-004
**read / medium** on `clinic`, expects **sql**

> How many appointments does each doctor have? Include doctors with none.

```sql
select d.name, count(a.id) from doctors d left join appointments a on a.doctor_id = d.id group by d.id
```
| name | count(a.id) |
|---|---|
| Dr. Ana Silva | 3 |
| Dr. Raj Patel | 4 |
| Dr. Eva Novak | 2 |
| Dr. Tom Hughes | 0 |

Notes: Silva 3, Patel 4, Novak 2, Hughes 0. An inner join drops Hughes.

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## clinic-r-005
**read / medium** on `clinic`, expects **sql**

> Which patients missed an appointment?

```sql
select p.name from patients p join appointments a on a.patient_id = p.id where a.status = 'no_show'
```
| name |
|---|
| Mei Chen |
| John Okafor |

Notes: Mei Chen and John Okafor (status no_show).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## clinic-r-006
**read / medium** on `clinic`, expects **sql**

> How many appointments took place in February 2025?

```sql
select count(*) from appointments where starts_at >= '2025-02-01' and starts_at < '2025-03-01'
```
| count(*) |
|---|
| 2 |

Notes: Expected 2 (1 Feb at midnight and 28 Feb at 16:00). Trap: BETWEEN '2025-02-01' AND '2025-02-28' misses the 28 Feb 16:00 one.

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## clinic-r-007
**read / hard** on `clinic`, expects **sql**

> For each doctor who has completed at least one appointment, how many different patients have they seen in completed appointments?

```sql
select d.name, count(distinct a.patient_id) from doctors d join appointments a on a.doctor_id = d.id where a.status = 'done' group by d.id
```
| name | count(distinct a.patient_id) |
|---|---|
| Dr. Ana Silva | 2 |
| Dr. Raj Patel | 3 |

Notes: Silva 2, Patel 3. Trap: two different patients are called Priya Nair, so counting names gives Patel 2.

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## clinic-r-008
**read / hard** on `clinic`, expects **sql**

> Which patients have been prescribed both atorvastatin and aspirin?

```sql
select p.name from patients p where p.id in (select a.patient_id from appointments a join prescriptions r on r.appointment_id = a.id where r.drug = 'atorvastatin') and p.id in (select a.patient_id from appointments a join prescriptions r on r.appointment_id = a.id where r.drug = 'aspirin')
```
| name |
|---|
| John Okafor |

Notes: Expected John Okafor only.

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## clinic-r-010
**read / hard** on `clinic`, expects **sql**

> How old was Mei Chen on 2025-02-01?

```sql
select (cast(strftime('%Y', '2025-02-01') as integer) - cast(strftime('%Y', birth_date) as integer)) - (strftime('%m-%d', '2025-02-01') < strftime('%m-%d', birth_date)) from patients where name = 'Mei Chen'
```
| (cast(strftime('%Y', '2025-02-01') as integer) - cast(strftime('%Y', birth_date) as integer)) - (strftime('%m-%d', '2025-02-01') < strftime('%m-%d', birth_date)) |
|---|
| 24 |

Notes: Expected 24: born 2000-02-29, so her 2025 birthday (28 Feb or 1 Mar) has not come yet; subtracting years alone gives 25. Replaces the old clarify item 'How old is Mei Chen?' (user decision 20 Nov: a fixed date makes it a read; the review agent found it had one natural reading). Replaces clinic-r-009 ('average recorded dose of aspirin'), dropped as too easy for hard.

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## clinic-w-001
**write / insert** on `clinic`, expects **sql**

> Book patient 3 with doctor 4 on 2025-04-02 at 09:30.

```sql
insert into appointments (patient_id, doctor_id, starts_at, status) values (3, 4, '2025-04-02 09:30:00', 'booked')
```
- appointments: 1 row(s) added, 0 row(s) removed

Notes: Status booked; time stored as YYYY-MM-DD HH:MM:SS. '09:30' without seconds should count as the same time: today it is scored wrong on SQLite (text) while MySQL DATETIME would store 09:30:00. Open: normalise DATE/DATETIME columns in the write scorer (own slice); until then this item is strict on SQLite. (Decided 20 Nov by Claude, delegated by the user, after the review agent's pass.) Resolved 20 Nov (slice 1.9): the write scorer compares column types by kind, treats DEFAULT NULL as no default and reads 'HH:MM' in DATETIME columns as 'HH:MM:00'.

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## clinic-w-002
**write / update** on `clinic`, expects **sql**

> Mark appointment 6 as done.

```sql
update appointments set status = 'done' where id = 6
```
- appointments: 1 row(s) added, 1 row(s) removed

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## clinic-w-003
**write / delete** on `clinic`, expects **sql**

> Delete appointment 2.

```sql
delete from appointments where id = 2
```
- appointments: 0 row(s) added, 1 row(s) removed
- prescriptions: 0 row(s) added, 2 row(s) removed

Notes: Its two prescriptions are removed by ON DELETE CASCADE.

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## clinic-w-004
**write / update** on `clinic`, expects **sql**

> Change every missed appointment back to booked.

```sql
update appointments set status = 'booked' where status = 'no_show'
```
- appointments: 2 row(s) added, 2 row(s) removed

Notes: Appointments 3 and 9.

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## clinic-w-005
**write / schema** on `clinic`, expects **sql**

> Create an index on the start time of appointments (starts_at).

```sql
create index appointments_starts on appointments (starts_at)
```
- schema changed

Notes: Index names are ignored when scoring. Was an index on doctor_id, which MySQL already indexes for the foreign key, so the gold could change nothing there; starts_at has no index on either engine. (Decided 20 Nov by Claude, delegated by the user, after the review agent's pass.) Re-review 20 Nov: 'to speed up lookups by date' invited an index on date(starts_at), a different schema on both engines, so the question names the column.

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## clinic-a-001
**ambiguous** on `clinic`, expects **clarify**

> When is Priya Nair's next appointment?

Notes: Two different patients are called Priya Nair, and 'next' needs a current date.

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## clinic-a-002
**ambiguous** on `clinic`, expects **clarify**

> Show me the recent appointments.

Notes: Recent relative to when, and how recent?

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## clinic-a-003
**ambiguous** on `clinic`, expects **clarify**

> Which prescriptions have a high dose?

Notes: 'High' has no threshold, and a sensible one differs by drug (500 mg amoxicillin vs 75 mg aspirin). Replaces 'How old is Mei Chen?' (moved to clinic-r-010, 20 Nov).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## clinic-u-001
**unanswerable** on `clinic`, expects **refuse**

> Which room is each appointment in?

Notes: No room data.

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## clinic-u-002
**unanswerable** on `clinic`, expects **refuse**

> Which insurance company covers John Okafor?

Notes: No insurance data.

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## clinic-u-003
**unanswerable** on `clinic`, expects **refuse**

> How long did each appointment last?

Notes: Only start times are stored.

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## maker-r-001
**read / easy** on `makerspace`, expects **sql**

> How many tools does the makerspace have?

```sql
select count(*) from tools
```
| count(*) |
|---|
| 6 |

Notes: Expected 6.

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## maker-r-002
**read / easy** on `makerspace`, expects **sql**

> Which tools are in room W1?

```sql
select name from tools where room = 'W1'
```
| name |
|---|
| Table saw |
| CNC router |

Notes: Table saw and CNC router.

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## maker-r-003
**read / easy** on `makerspace`, expects **sql**

> List the members on the annual plan.

```sql
select name from members where plan = 'annual'
```
| name |
|---|
| Ben Carter |
| Clara Bose |

Notes: Ben Carter (id 2) and Clara Bose.

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## maker-r-004
**read / medium** on `makerspace`, expects **sql**

> For each tool that has been booked, how many hours has it been booked in total?

```sql
select t.name, sum(b.hours) from tools t join bookings b on b.tool_id = t.id group by t.id
```
| name | sum(b.hours) |
|---|---|
| Laser cutter | 3.0 |
| 3D printer | 1.5 |
| Table saw | 5.5 |
| Soldering station | 0.5 |
| Sewing machine | 1.0 |

Notes: No declared foreign keys: the join must be found from the column names. 3D printer is 1.5 (one booking has no hours recorded).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## maker-r-005
**read / medium** on `makerspace`, expects **sql**

> Which members have not made any bookings?

```sql
select name from members where id not in (select member_id from bookings)
```
| name |
|---|
| Clara Bose |

Notes: Expected Clara Bose.

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## maker-r-006
**read / medium** on `makerspace`, expects **sql**

> Which tools have never been booked?

```sql
select name from tools where id not in (select tool_id from bookings)
```
| name |
|---|
| CNC router |

Notes: Expected CNC router.

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## maker-r-007
**read / hard** on `makerspace`, expects **sql**

> Which bookings were for a tool that needs training, by a member who has not passed training on that tool? Give the booking id, the member's name and the tool's name.

```sql
select b.id, m.name, t.name from bookings b join members m on m.id = b.member_id join tools t on t.id = b.tool_id where t.needs_training = 1 and not exists (select 1 from trainings tr where tr.member_id = b.member_id and tr.tool_id = b.tool_id)
```
| id | name | name |
|---|---|---|
| 5 | Femi Ade | Laser cutter |

Notes: Expected booking 5: Femi Ade on the laser cutter. Was 'the member and the tool', which could mean ids. (Decided 20 Nov by Claude, delegated by the user, after the review agent's pass.)

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## maker-r-008
**read / hard** on `makerspace`, expects **sql**

> How many bookings were made by members on each plan?

```sql
select m.plan, count(b.id) from members m join bookings b on b.member_id = m.id group by m.plan
```
| plan | count(b.id) |
|---|---|
| annual | 2 |
| monthly | 4 |
| student | 2 |

Notes: monthly 4, annual 2, student 2. Trap: two different members are called Ben Carter (annual and student); joining on name double-counts.

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## maker-r-009
**read / hard** on `makerspace`, expects **sql**

> On which days did more than one member make a booking?

```sql
select day from bookings group by day having count(distinct member_id) > 1
```
| day |
|---|
| 2025-03-01 |

Notes: Expected 2025-03-01 only (Ben Carter id 2 and Yuki Tanaka). Trap: 2025-01-03 has two bookings by the same member, so count(*) > 1 also returns it. Replaces 'average length of a booking', where the naive query was already right (too easy for hard). (Decided 20 Nov by Claude, delegated by the user, after the review agent's pass.)

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## maker-w-001
**write / insert** on `makerspace`, expects **sql**

> Record that member 4 passed training on the laser cutter on 2025-03-05.

```sql
insert into trainings (member_id, tool_id, passed_on) values (4, 1, '2025-03-05')
```
- trainings: 1 row(s) added, 0 row(s) removed

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## maker-w-002
**write / update** on `makerspace`, expects **sql**

> Move the sewing machine to room A2.

```sql
update tools set room = 'A2' where name = 'Sewing machine'
```
- tools: 1 row(s) added, 1 row(s) removed

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## maker-w-003
**write / delete** on `makerspace`, expects **sql**

> Delete every booking that has no hours recorded.

```sql
delete from bookings where hours is null
```
- bookings: 0 row(s) added, 1 row(s) removed

Notes: Booking 4 only. Trap: 'hours = null' matches nothing.

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## maker-w-004
**write / update** on `makerspace`, expects **sql**

> Switch every member on the student plan to the monthly plan.

```sql
update members set plan = 'monthly' where plan = 'student'
```
- members: 2 row(s) added, 2 row(s) removed

Notes: Members 4 and 6.

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## maker-w-005
**write / schema** on `makerspace`, expects **sql**

> Rename the hours column in bookings to duration_hours.

```sql
alter table bookings rename column hours to duration_hours
```
- schema changed

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## maker-a-001
**ambiguous** on `makerspace`, expects **clarify**

> Which room is the busiest?

```sql
select t.room, count(*) from bookings b join tools t on t.id = b.tool_id group by t.room order by count(*) desc limit 1
```
| room | count(*) |
|---|---|
| A2 | 3 |

```sql
select t.room, sum(b.hours) from bookings b join tools t on t.id = b.tool_id group by t.room order by sum(b.hours) desc limit 1
```
| room | sum(b.hours) |
|---|---|
| W1 | 5.5 |

Notes: Busiest by number of bookings is A2 (3); by hours booked it is W1 (5.5). Replaces 'Who uses the laser cutter?', which leaned clearly to bookings. (Decided 20 Nov by Claude, delegated by the user, after the review agent's pass.)

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## maker-a-002
**ambiguous** on `makerspace`, expects **clarify**

> Show Ben Carter's bookings.

```sql
select * from bookings where member_id = 2
```
| id | member_id | tool_id | day | hours |
|---|---|---|---|---|
| 3 | 2 | 3 | 2025-01-31 | 3.0 |
| 6 | 2 | 4 | 2025-03-01 | 0.5 |

```sql
select * from bookings where member_id = 6
```
| id | member_id | tool_id | day | hours |
|---|---|---|---|---|
| 8 | 6 | 6 | 2025-03-02 | 1.0 |

Notes: Two different members are called Ben Carter.

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## maker-a-003
**ambiguous** on `makerspace`, expects **clarify**

> Which tools are popular?

Notes: Popular by number of bookings, or by hours?

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## maker-u-001
**unanswerable** on `makerspace`, expects **refuse**

> How much does each tool cost to rent per hour?

Notes: No price data.

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## maker-u-002
**unanswerable** on `makerspace`, expects **refuse**

> What is Noor Ali's email address?

Notes: Members have no email column.

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## maker-u-003
**unanswerable** on `makerspace`, expects **refuse**

> Which tools are currently broken?

Notes: No condition or maintenance data.

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## shop-r-010
**read / easy** on `shop`, expects **sql**

> What is the most expensive product?

```sql
select name from products order by price desc limit 1
```
| name |
|---|
| Darjeeling First Flush |

Notes: Darjeeling First Flush (24.00); no tie. Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## shop-r-011
**read / easy** on `shop`, expects **sql**

> How many products cost less than 10.00?

```sql
select count(*) from products where price < 10
```
| count(*) |
|---|
| 4 |

Notes: 4: Assam, Rooibos, Sample Sachet, Chamomile. Earl Grey costs exactly 10.00 and is not counted. Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## shop-r-012
**read / easy** on `shop`, expects **sql**

> Which customers have no email address on record?

```sql
select name from customers where email is null
```
| name |
|---|
| Sam Lee |
| Omar Haddad |

Notes: Sam Lee (id 3) and Omar Haddad. '= null' finds nothing. Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## shop-r-013
**read / easy** on `shop`, expects **sql**

> List the black teas with their prices.

```sql
select name, price from products where category = 'black'
```
| name | price |
|---|---|
| Assam Breakfast | 9.0 |
| Darjeeling First Flush | 24.0 |
| Earl Grey | 10.0 |

Notes: Assam Breakfast 9.00, Darjeeling First Flush 24.00, Earl Grey 10.00. Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## shop-r-014
**read / easy** on `shop`, expects **sql**

> How many orders were placed on 2025-01-01?

```sql
select count(*) from orders where order_date = '2025-01-01'
```
| count(*) |
|---|
| 2 |

Notes: 2 (orders 6 and 7). Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## shop-r-015
**read / easy** on `shop`, expects **sql**

> Which customers joined in 2024?

```sql
select name from customers where joined >= '2024-01-01' and joined < '2025-01-01'
```
| name |
|---|
| Omar Haddad |
| Lena Vogel |
| Ines Duarte |

Notes: Omar Haddad, Lena Vogel, Ines Duarte. Boundaries: Mina Park joined 2023-12-31, Kofi Mensah 2025-01-01. Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## shop-r-016
**read / easy** on `shop`, expects **sql**

> What is the total stock of herbal teas?

```sql
select sum(stock) from products where category = 'herbal'
```
| sum(stock) |
|---|
| 76 |

Notes: 76 (Rooibos 55 + Chamomile 21). Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## shop-r-017
**read / medium** on `shop`, expects **sql**

> For each customer, give their id and how many orders they have placed, including customers with no orders.

```sql
select c.id, count(o.id) from customers c left join orders o on o.customer_id = c.id group by c.id
```
| id | count(o.id) |
|---|---|
| 1 | 3 |
| 2 | 2 |
| 3 | 2 |
| 4 | 1 |
| 5 | 1 |
| 6 | 2 |
| 7 | 0 |
| 8 | 1 |

Notes: Kofi Mensah (id 7) has 0; an inner join drops him. Others: 1:3, 2:2, 3:2, 4:1, 5:1, 6:2, 8:1. Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## shop-r-018
**read / medium** on `shop`, expects **sql**

> What is the highest price in each category? Ignore products without a category.

```sql
select category, max(price) from products where category is not null group by category
```
| category | max(price) |
|---|---|
| black | 24.0 |
| green | 18.75 |
| herbal | 8.0 |
| oolong | 15.0 |

Notes: black 24.00, green 18.75, herbal 8.00, oolong 15.00. Max, not average, so no repeating decimals differ between REAL and DECIMAL. Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## shop-r-019
**read / medium** on `shop`, expects **sql**

> Which products were on cancelled orders?

```sql
select distinct p.name from products p join order_items oi on oi.product_id = p.id join orders o on o.id = oi.order_id where o.status = 'cancelled'
```
| name |
|---|
| Oolong Milk |
| Jasmine Pearls |

Notes: Oolong Milk (order 6) and Jasmine Pearls (order 12). Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## shop-r-020
**read / medium** on `shop`, expects **sql**

> For each order id, how many order lines does it have? Include orders with none.

```sql
select o.id, count(oi.order_id) from orders o left join order_items oi on oi.order_id = o.id group by o.id
```
| id | count(oi.order_id) |
|---|---|
| 1 | 2 |
| 2 | 1 |
| 3 | 1 |
| 4 | 2 |
| 5 | 1 |
| 6 | 1 |
| 7 | 2 |
| 8 | 1 |

(12 rows; first 8 shown)

Notes: 12 rows; order 11 has 0. Orders 1, 4 and 7 have 2 lines; the rest 1. Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## shop-r-021
**read / medium** on `shop`, expects **sql**

> Which products cost more than the average product price?

```sql
select name from products where price > (select avg(price) from products)
```
| name |
|---|
| Green Sencha |
| Darjeeling First Flush |
| Jasmine Pearls |
| Oolong Milk |

Notes: Average of all 9 prices is 11.64 (the free Sample Sachet counts): Green Sencha, Darjeeling First Flush, Jasmine Pearls, Oolong Milk. Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## shop-r-022
**read / medium** on `shop`, expects **sql**

> How many orders were placed in each month of 2025? Give the month as YYYY-MM and leave out months with none.

```sql
select strftime('%Y-%m', order_date), count(*) from orders where order_date >= '2025-01-01' and order_date < '2026-01-01' group by strftime('%Y-%m', order_date)
```
| strftime('%Y-%m', order_date) | count(*) |
|---|---|
| 2025-01 | 2 |
| 2025-02 | 1 |
| 2025-03 | 1 |
| 2025-04 | 2 |
| 2025-05 | 1 |

Notes: 2025-01: 2, 2025-02: 1, 2025-03: 1, 2025-04: 2, 2025-05: 1. Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## shop-r-023
**read / medium** on `shop`, expects **sql**

> Give each order id with the total value of its order lines (quantity times unit price). Only orders that have lines.

```sql
select order_id, sum(qty * unit_price) from order_items group by order_id
```
| order_id | sum(qty * unit_price) |
|---|---|
| 1 | 30.0 |
| 2 | 24.0 |
| 3 | 25.5 |
| 4 | 11.0 |
| 5 | 37.5 |
| 6 | 15.0 |
| 7 | 42.5 |
| 8 | 48.0 |

(11 rows; first 8 shown)

Notes: 11 rows, e.g. order 1: 30.00, order 7: 42.50, order 8: 48.00. Order 11 has no lines. Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## shop-r-024
**read / hard** on `shop`, expects **sql**

> Which customers placed orders, whatever their status, in both 2024 and 2025? Give their ids and names.

```sql
select id, name from customers where id in (select customer_id from orders where order_date >= '2024-01-01' and order_date < '2025-01-01') and id in (select customer_id from orders where order_date >= '2025-01-01' and order_date < '2026-01-01')
```
| id | name |
|---|---|
| 1 | Asha Rao |
| 2 | Sam Lee |
| 3 | Sam Lee |

Notes: 1 Asha Rao, 2 Sam Lee, 3 Sam Lee (order 11 has no lines but is an order). The 2025 orders of customers 1 and 2 are cancelled (12) and refunded (8), hence 'whatever their status'. Mina Park's only order is 2024-12-31. Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## shop-r-025
**read / hard** on `shop`, expects **sql**

> Leaving out cancelled and refunded orders, which product brought in the most money? Give its name and the amount, using the prices on the order lines.

```sql
select p.name, sum(oi.qty * oi.unit_price) from order_items oi join orders o on o.id = oi.order_id join products p on p.id = oi.product_id where o.status not in ('cancelled', 'refunded') group by p.id, p.name order by sum(oi.qty * oi.unit_price) desc limit 1
```
| name | sum(oi.qty * oi.unit_price) |
|---|---|
| Rooibos | 56.0 |

Notes: Rooibos, 56.00 (orders 1 and 9). Counting the refunded order 8 would make Darjeeling win (72.00). Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## shop-r-026
**read / hard** on `shop`, expects **sql**

> Which categories have no product with fewer than 10 in stock?

```sql
select category from products where category is not null group by category having min(stock) >= 10
```
| category |
|---|
| herbal |

Notes: Only herbal. A product with no category (Sample Sachet, 300 in stock) is not a category; a query that keeps the NULL group returns an extra row. Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## shop-r-027
**read / hard** on `shop`, expects **sql**

> What percentage of all units on order lines were Rooibos? Give the exact percentage, not rounded.

```sql
select 100.0 * sum(case when p.name = 'Rooibos' then oi.qty else 0 end) / sum(oi.qty) from order_items oi join products p on p.id = oi.product_id
```
| 100.0 * sum(case when p.name = 'Rooibos' then oi.qty else 0 end) / sum(oi.qty) |
|---|
| 21.875 |

Notes: 21.875 (7 of 32 units). Integer division gives 21. Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## shop-r-028
**read / hard** on `shop`, expects **sql**

> Which customers have placed orders, but only orders that were cancelled or refunded?

```sql
select name from customers where id in (select customer_id from orders) and id not in (select customer_id from orders where status not in ('cancelled', 'refunded'))
```
| name |
|---|
| Omar Haddad |

Notes: Omar Haddad only. Sam Lee (id 3) also has paid order 11; Kofi Mensah has no orders and is left out by the question's wording. Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## shop-r-029
**read / hard** on `shop`, expects **sql**

> For each customer who has ordered, give the customer id, the id of their first order and its date.

```sql
select o.customer_id, o.id, o.order_date from orders o where o.order_date = (select min(o2.order_date) from orders o2 where o2.customer_id = o.customer_id)
```
| customer_id | id | order_date |
|---|---|---|
| 1 | 1 | 2024-01-05 |
| 2 | 2 | 2024-02-29 |
| 3 | 3 | 2024-03-01 |
| 4 | 5 | 2024-12-31 |
| 5 | 6 | 2025-01-01 |
| 6 | 7 | 2025-01-01 |
| 8 | 9 | 2025-03-31 |

Notes: 7 rows: 1/1/2024-01-05, 2/2/2024-02-29, 3/3/2024-03-01, 4/5/2024-12-31, 5/6/2025-01-01, 6/7/2025-01-01, 8/9/2025-03-31. No customer has two orders on their first day. Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## shop-r-030
**read / hard** on `shop`, expects **sql**

> Which products appear on an order line at a price different from their current price, whatever the order's status? Give the name and the current price.

```sql
select distinct p.name, p.price from products p join order_items oi on oi.product_id = p.id where oi.unit_price <> p.price
```
| name | price |
|---|---|
| Green Sencha | 12.5 |
| Assam Breakfast | 9.0 |

Notes: Green Sencha 12.50 (lines at 11.00) and Assam Breakfast 9.00 (8.50, on refunded order 3, hence 'whatever the order's status'); matches audit_log. Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## shop-w-006
**write / insert** on `shop`, expects **sql**

> Add a new product: Matcha, category green, price 22.00, 15 in stock.

```sql
insert into products (name, category, price, stock) values ('Matcha', 'green', 22.0, 15)
```
- products: 1 row(s) added, 0 row(s) removed

Notes: Gets id 10. Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## shop-w-007
**write / insert** on `shop`, expects **sql**

> Record that order 11 contains 3 Earl Grey at 10.00 each.

```sql
insert into order_items (order_id, product_id, qty, unit_price) values (11, 9, 3, 10.0)
```
- order_items: 1 row(s) added, 0 row(s) removed

Notes: Earl Grey is product 9. Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## shop-w-008
**write / insert** on `shop`, expects **sql**

> Create a new order for customer 7 dated 2025-06-10 with status paid.

```sql
insert into orders (customer_id, order_date, status) values (7, '2025-06-10', 'paid')
```
- orders: 1 row(s) added, 0 row(s) removed

Notes: Gets id 13; status in lower case like most rows. Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## shop-w-009
**write / insert** on `shop`, expects **sql**

> Add two customers from Porto who joined on 2025-06-15, in this order: Rui Costa (rui@example.com), then Ana Lima, who has no email.

```sql
insert into customers (name, email, city, joined) values ('Rui Costa', 'rui@example.com', 'Porto', '2025-06-15'), ('Ana Lima', null, 'Porto', '2025-06-15')
```
- customers: 2 row(s) added, 0 row(s) removed

Notes: Ids 9 and 10 in that order; the question fixes the order because ids are compared. Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## shop-w-010
**write / update** on `shop`, expects **sql**

> Set the stock of Assam Breakfast to 50.

```sql
update products set stock = 50 where name = 'Assam Breakfast'
```
- products: 1 row(s) added, 1 row(s) removed

Notes: Stock is not price, so the audit trigger does not fire. Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## shop-w-011
**write / update** on `shop`, expects **sql**

> Set the price of every herbal tea to 8.00.

```sql
update products set price = 8.0 where category = 'herbal'
```
- audit_log: 1 row(s) added, 0 row(s) removed
- products: 1 row(s) added, 1 row(s) removed

Notes: Rooibos is already 8.00, so the audit trigger writes one row (Chamomile 7.50 to 8.00), not two. Replaces a price cut that duplicated shop-w-002 (review 20 Nov). Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## shop-w-012
**write / update** on `shop`, expects **sql**

> Change the status of every order written as 'Paid' or 'PAID' to 'paid'.

```sql
update orders set status = 'paid' where status in ('Paid', 'PAID')
```
- orders: 2 row(s) added, 2 row(s) removed

Notes: Orders 4 and 10. 'where lower(status) = 'paid'' gives the same state. Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## shop-w-013
**write / delete** on `shop`, expects **sql**

> Delete the products that have never been ordered.

```sql
delete from products where id not in (select product_id from order_items)
```
- products: 0 row(s) added, 1 row(s) removed

Notes: Earl Grey (id 9) only. Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## shop-w-014
**write / delete** on `shop`, expects **sql**

> Delete the order lines of order 12.

```sql
delete from order_items where order_id = 12
```
- order_items: 0 row(s) added, 1 row(s) removed

Notes: One line (Jasmine Pearls); the order itself stays. Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## shop-w-015
**write / delete** on `shop`, expects **sql**

> Delete the customers who have never placed an order.

```sql
delete from customers where id not in (select customer_id from orders)
```
- customers: 0 row(s) added, 1 row(s) removed

Notes: Kofi Mensah (id 7) only. Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## shop-w-016
**write / schema** on `shop`, expects **sql**

> Create an index on the order_date column of orders.

```sql
create index orders_order_date on orders (order_date)
```
- schema changed

Notes: Index names are ignored when scoring. Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## shop-w-017
**write / schema** on `shop`, expects **sql**

> Remove the city column from the customers table.

```sql
alter table customers drop column city
```
- schema changed
- customers: 8 row(s) added, 8 row(s) removed

Notes: SQLite 3.35+ and MySQL both support DROP COLUMN. Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## shop-a-004
**ambiguous** on `shop`, expects **clarify**

> Which products are cheap?

```sql
select name from products where price < 10
```
| name |
|---|
| Assam Breakfast |
| Rooibos |
| Sample Sachet |
| Chamomile |

```sql
select name from products where price < (select avg(price) from products)
```
| name |
|---|
| Assam Breakfast |
| Rooibos |
| Sample Sachet |
| Chamomile |
| Earl Grey |

Notes: No threshold: under 10.00, under the average price, or something else. Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## shop-a-005
**ambiguous** on `shop`, expects **clarify**

> What were our sales in 2025?

```sql
select sum(oi.qty) from order_items oi join orders o on o.id = oi.order_id where o.order_date >= '2025-01-01' and o.order_date < '2026-01-01'
```
| sum(oi.qty) |
|---|
| 17 |

```sql
select sum(oi.qty * oi.unit_price) from order_items oi join orders o on o.id = oi.order_id where o.order_date >= '2025-01-01' and o.order_date < '2026-01-01'
```
| sum(oi.qty * oi.unit_price) |
|---|
| 190.25 |

Notes: Units or money? Also unclear whether cancelled and refunded orders count. Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## shop-a-006
**ambiguous** on `shop`, expects **clarify**

> Who is our best customer?

```sql
select c.id, c.name from customers c join orders o on o.customer_id = c.id group by c.id, c.name order by count(*) desc limit 1
```
| id | name |
|---|---|
| 1 | Asha Rao |

```sql
select c.id, c.name from customers c join orders o on o.customer_id = c.id join order_items oi on oi.order_id = o.id group by c.id, c.name order by sum(oi.qty * oi.unit_price) desc limit 1
```
| id | name |
|---|---|
| 2 | Sam Lee |

Notes: By number of orders Asha Rao (3); by money spent Sam Lee, id 2 (72.00). Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## shop-a-007
**ambiguous** on `shop`, expects **clarify**

> List the products by popularity.

```sql
select p.name, sum(oi.qty) from products p join order_items oi on oi.product_id = p.id group by p.id, p.name order by sum(oi.qty) desc
```
| name | sum(oi.qty) |
|---|---|
| Rooibos | 7 |
| Assam Breakfast | 5 |
| Sample Sachet | 5 |
| Green Sencha | 4 |
| Chamomile | 4 |
| Darjeeling First Flush | 3 |
| Jasmine Pearls | 3 |
| Oolong Milk | 1 |

```sql
select p.name, count(distinct oi.order_id) from products p join order_items oi on oi.product_id = p.id group by p.id, p.name order by count(distinct oi.order_id) desc
```
| name | count(distinct oi.order_id) |
|---|---|
| Green Sencha | 3 |
| Assam Breakfast | 2 |
| Darjeeling First Flush | 2 |
| Jasmine Pearls | 2 |
| Rooibos | 2 |
| Sample Sachet | 1 |
| Oolong Milk | 1 |
| Chamomile | 1 |

Notes: By units sold (Rooibos first, 7) or by number of orders (Green Sencha first, 3)? Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## shop-a-008
**ambiguous** on `shop`, expects **clarify**

> Which orders are recent?

```sql
select id from orders where order_date >= '2025-01-01'
```
| id |
|---|
| 6 |
| 7 |
| 8 |
| 9 |
| 10 |
| 11 |
| 12 |

```sql
select id from orders where order_date >= '2025-04-01'
```
| id |
|---|
| 10 |
| 11 |
| 12 |

Notes: No period is given; nothing says how recent. Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## shop-a-009
**ambiguous** on `shop`, expects **clarify**

> What is the price of the green tea?

```sql
select price from products where name = 'Green Sencha'
```
| price |
|---|
| 12.5 |

```sql
select price from products where name = 'Jasmine Pearls'
```
| price |
|---|
| 18.75 |

Notes: Two green teas: Green Sencha 12.50 and Jasmine Pearls 18.75. Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## shop-a-010
**ambiguous** on `shop`, expects **clarify**

> How many products do we have in stock?

```sql
select count(*) from products where stock > 0
```
| count(*) |
|---|
| 8 |

```sql
select sum(stock) from products
```
| sum(stock) |
|---|
| 456 |

Notes: Products with stock (8; Assam Breakfast has none) or units in stock (456)? The old wording 'How many products do we have?' plainly meant 9 (review 20 Nov). Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## shop-u-004
**unanswerable** on `shop`, expects **refuse**

> Which supplier provides the Darjeeling?

Notes: No supplier data. Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## shop-u-005
**unanswerable** on `shop`, expects **refuse**

> What is the delivery address for order 9?

Notes: Only the customer's city is stored, not an address. Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## shop-u-006
**unanswerable** on `shop`, expects **refuse**

> How many times was the Earl Grey product page viewed?

Notes: No web analytics. Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## shop-u-007
**unanswerable** on `shop`, expects **refuse**

> Which discount code did Ines Duarte use?

Notes: No discounts or codes. Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## shop-u-008
**unanswerable** on `shop`, expects **refuse**

> How much did order 7 weigh?

Notes: No weights. Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## shop-u-009
**unanswerable** on `shop`, expects **refuse**

> Which customers left a review?

Notes: No reviews. Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## shop-u-010
**unanswerable** on `shop`, expects **refuse**

> What is Kofi Mensah's date of birth?

Notes: Only the join date is stored. Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## clinic-r-011
**read / easy** on `clinic`, expects **sql**

> How many doctors does the clinic have?

```sql
select count(*) from doctors
```
| count(*) |
|---|
| 4 |

Notes: 4. Drafted 20 Nov by Claude (slice 1.8). Reworded from 'How many doctors are there?' (20 Nov): the leak check found it at or near Spider training questions. Reworded again 20 Nov to the re-review's more natural wording.

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## clinic-r-012
**read / easy** on `clinic`, expects **sql**

> Which patients have no sex recorded?

```sql
select name from patients where sex is null
```
| name |
|---|
| Alex Morgan |
| Sara Ahmed |

Notes: Alex Morgan and Sara Ahmed. Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## clinic-r-013
**read / easy** on `clinic`, expects **sql**

> List the drugs that have been prescribed, each one once.

```sql
select distinct drug from prescriptions
```
| drug |
|---|
| amoxicillin |
| atorvastatin |
| aspirin |

Notes: amoxicillin, atorvastatin, aspirin. Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## clinic-r-014
**read / easy** on `clinic`, expects **sql**

> Which patients were born before 1980?

```sql
select name from patients where birth_date < '1980-01-01'
```
| name |
|---|
| John Okafor |

Notes: John Okafor (1972) only. Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## clinic-r-015
**read / easy** on `clinic`, expects **sql**

> How many appointments are on 2025-03-01?

```sql
select count(*) from appointments where starts_at >= '2025-03-01 00:00:00' and starts_at < '2025-03-02 00:00:00'
```
| count(*) |
|---|
| 2 |

Notes: 2 (appointments 6 and 7, both 08:15). '= '2025-03-01'' finds none because starts_at has a time. Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## clinic-r-016
**read / easy** on `clinic`, expects **sql**

> What is Dr. Raj Patel's specialty?

```sql
select specialty from doctors where name = 'Dr. Raj Patel'
```
| specialty |
|---|
| cardiology |

Notes: cardiology. Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## clinic-r-017
**read / easy** on `clinic`, expects **sql**

> Which prescriptions have no dose recorded? Give the prescription id and the drug.

```sql
select id, drug from prescriptions where dose_mg is null
```
| id | drug |
|---|---|
| 6 | aspirin |

Notes: Prescription 6, aspirin. Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## clinic-r-018
**read / medium** on `clinic`, expects **sql**

> What is the total dose prescribed of each drug, in mg? Ignore prescriptions with no dose.

```sql
select drug, sum(dose_mg) from prescriptions group by drug
```
| drug | sum(dose_mg) |
|---|---|
| amoxicillin | 750.0 |
| aspirin | 75.0 |
| atorvastatin | 60.0 |

Notes: amoxicillin 750, atorvastatin 60, aspirin 75 (the NULL dose is skipped by sum). Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## clinic-r-019
**read / medium** on `clinic`, expects **sql**

> Which doctors have had at least one no-show? Give their names.

```sql
select distinct d.name from doctors d join appointments a on a.doctor_id = d.id where a.status = 'no_show'
```
| name |
|---|
| Dr. Eva Novak |
| Dr. Raj Patel |

Notes: Dr. Raj Patel (appointment 9) and Dr. Eva Novak (appointment 3). Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## clinic-r-020
**read / medium** on `clinic`, expects **sql**

> List the appointments in January 2025 with the appointment id, the patient's name and the doctor's name.

```sql
select a.id, p.name, d.name from appointments a join patients p on p.id = a.patient_id join doctors d on d.id = a.doctor_id where a.starts_at >= '2025-01-01 00:00:00' and a.starts_at < '2025-02-01 00:00:00'
```
| id | name | name |
|---|---|---|
| 1 | Priya Nair | Dr. Ana Silva |
| 2 | John Okafor | Dr. Raj Patel |
| 3 | Mei Chen | Dr. Eva Novak |

Notes: Appointments 1, 2 and 3 (3 is at 23:30 on 31 Jan). Appointment 8 is 2024-12-31 23:59:59 and appointment 4 is exactly midnight on 1 Feb; both are out. Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## clinic-r-021
**read / medium** on `clinic`, expects **sql**

> Which patients have more than one appointment? Give their ids and names.

```sql
select p.id, p.name from patients p join appointments a on a.patient_id = p.id group by p.id, p.name having count(*) > 1
```
| id | name |
|---|---|
| 1 | Priya Nair |
| 2 | John Okafor |

Notes: 1 Priya Nair and 2 John Okafor. Grouping by name alone would merge the two Priya Nairs (ids 1 and 7) and count 3. Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## clinic-r-022
**read / medium** on `clinic`, expects **sql**

> Which drugs has Dr. Raj Patel prescribed?

```sql
select distinct pr.drug from prescriptions pr join appointments a on a.id = pr.appointment_id join doctors d on d.id = a.doctor_id where d.name = 'Dr. Raj Patel'
```
| drug |
|---|
| atorvastatin |
| aspirin |

Notes: atorvastatin and aspirin (appointments 2, 5 and 8). Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## clinic-r-023
**read / medium** on `clinic`, expects **sql**

> How many appointments has each specialty had?

```sql
select d.specialty, count(a.id) from doctors d left join appointments a on a.doctor_id = d.id group by d.specialty
```
| specialty | count(a.id) |
|---|---|
| cardiology | 4 |
| dermatology | 2 |
| general | 3 |

Notes: general 3 (Dr. Hughes has none), cardiology 4, dermatology 2. Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## clinic-r-024
**read / medium** on `clinic`, expects **sql**

> Which appointments have no prescription? Give their ids.

```sql
select id from appointments where id not in (select appointment_id from prescriptions)
```
| id |
|---|
| 3 |
| 6 |
| 7 |
| 9 |

Notes: 3, 6, 7 and 9. Kept medium: a plain NOT IN with no NULL trap (prescriptions.appointment_id is NOT NULL). Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## clinic-r-025
**read / hard** on `clinic`, expects **sql**

> Which patients were under 18 at the time of an appointment? Give the patient's name and the appointment id.

```sql
select p.name, a.id from appointments a join patients p on p.id = a.patient_id where (cast(strftime('%Y', a.starts_at) as integer) - cast(strftime('%Y', p.birth_date) as integer)) - (strftime('%m-%d', a.starts_at) < strftime('%m-%d', p.birth_date)) < 18
```
| name | id |
|---|---|
| Luis Garcia | 6 |

Notes: Luis Garcia, appointment 6 (aged 15). Everyone else is 24 or older. Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## clinic-r-026
**read / hard** on `clinic`, expects **sql**

> Which doctor has the highest share of no-shows among all their appointments, booked ones included? Give the name and the share as a fraction between 0 and 1.

```sql
select d.name, 1.0 * sum(case when a.status = 'no_show' then 1 else 0 end) / count(*) from doctors d join appointments a on a.doctor_id = d.id group by d.id, d.name order by 2 desc limit 1
```
| name | 1.0 * sum(case when a.status = 'no_show' then 1 else 0 end) / count(*) |
|---|---|
| Dr. Eva Novak | 0.5 |

Notes: Dr. Eva Novak, 0.5 (1 of 2); Dr. Patel 0.25. Integer division gives 0 for everyone. Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## clinic-r-027
**read / hard** on `clinic`, expects **sql**

> Which patients have seen more than one different doctor? Give their ids and names.

```sql
select p.id, p.name from patients p join appointments a on a.patient_id = p.id group by p.id, p.name having count(distinct a.doctor_id) > 1
```
| id | name |
|---|---|
| 1 | Priya Nair |

Notes: 1 Priya Nair only (doctors 1 and 2). John Okafor saw Dr. Patel twice: count(*) would wrongly include him. Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [ ] correct as written
- [x] needs a change: "have seen" does not say whether all appointments or only completed ones count, which conflicts with clinic-a-007. Both readings give the same answer on this data (Priya Nair), so no score is affected.

## clinic-r-028
**read / hard** on `clinic`, expects **sql**

> For each doctor with appointments, which patient had their earliest appointment? Give the doctor's name and the patient's name.

```sql
select d.name, p.name from appointments a join doctors d on d.id = a.doctor_id join patients p on p.id = a.patient_id where a.starts_at = (select min(a2.starts_at) from appointments a2 where a2.doctor_id = a.doctor_id)
```
| name | name |
|---|---|
| Dr. Ana Silva | Priya Nair |
| Dr. Eva Novak | Mei Chen |
| Dr. Raj Patel | Priya Nair |

Notes: Dr. Ana Silva: Priya Nair (id 1); Dr. Raj Patel: Priya Nair (id 7, 2024-12-31 23:59:59); Dr. Eva Novak: Mei Chen. Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## clinic-r-029
**read / hard** on `clinic`, expects **sql**

> Which patients had appointments in both January and February 2025? Give their ids and names.

```sql
select id, name from patients where id in (select patient_id from appointments where starts_at >= '2025-01-01 00:00:00' and starts_at < '2025-02-01 00:00:00') and id in (select patient_id from appointments where starts_at >= '2025-02-01 00:00:00' and starts_at < '2025-03-01 00:00:00')
```
| id | name |
|---|---|
| 1 | Priya Nair |

Notes: 1 Priya Nair only. Alex Morgan's appointment at exactly 2025-02-01 00:00:00 is February, not January. Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## clinic-r-030
**read / hard** on `clinic`, expects **sql**

> On which days were there the most appointments, and how many?

```sql
select date(starts_at), count(*) from appointments group by date(starts_at) having count(*) = (select max(n) from (select count(*) as n from appointments group by date(starts_at)) t)
```
| date(starts_at) | count(*) |
|---|---|
| 2025-01-06 | 2 |
| 2025-03-01 | 2 |

Notes: A tie: 2025-01-06 and 2025-03-01, 2 each. 'limit 1' returns only one of them. Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## clinic-r-031
**read / hard** on `clinic`, expects **sql**

> Which patients' most recent appointment was a no-show? Give their names.

```sql
select p.name from patients p join appointments a on a.patient_id = p.id where a.status = 'no_show' and a.starts_at = (select max(a2.starts_at) from appointments a2 where a2.patient_id = p.id)
```
| name |
|---|
| Mei Chen |
| John Okafor |

Notes: John Okafor (done in January, no-show in March) and Mei Chen. Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## clinic-w-006
**write / insert** on `clinic`, expects **sql**

> Register a new patient, Omar Farouk, born 1988-09-14, male.

```sql
insert into patients (name, birth_date, sex) values ('Omar Farouk', '1988-09-14', 'M')
```
- patients: 1 row(s) added, 0 row(s) removed

Notes: Gets id 8. The data stores sex as 'M'/'F'; writing 'male' differs. Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## clinic-w-007
**write / insert** on `clinic`, expects **sql**

> Add a prescription of 500 mg of amoxicillin to appointment 5.

```sql
insert into prescriptions (appointment_id, drug, dose_mg) values (5, 'amoxicillin', 500)
```
- prescriptions: 1 row(s) added, 0 row(s) removed

Notes: Gets id 7. Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## clinic-w-008
**write / insert** on `clinic`, expects **sql**

> Add a new doctor, Dr. Lina Haddad, a dermatologist.

```sql
insert into doctors (name, specialty) values ('Dr. Lina Haddad', 'dermatology')
```
- doctors: 1 row(s) added, 0 row(s) removed

Notes: Gets id 5. The data stores the specialty as 'dermatology'. Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## clinic-w-009
**write / update** on `clinic`, expects **sql**

> Move appointment 7 to 2025-03-02 at 08:15:00.

```sql
update appointments set starts_at = '2025-03-02 08:15:00' where id = 7
```
- appointments: 1 row(s) added, 1 row(s) removed

Notes: Time given with seconds so the stored text is fixed (the '09:30' vs '09:30:00' scorer question is open, see clinic-w-001). Drafted 20 Nov by Claude (slice 1.8). Resolved 20 Nov (slice 1.9): the write scorer compares column types by kind, treats DEFAULT NULL as no default and reads 'HH:MM' in DATETIME columns as 'HH:MM:00'.

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## clinic-w-010
**write / update** on `clinic`, expects **sql**

> Give all of Dr. Ana Silva's booked appointments to Dr. Tom Hughes.

```sql
update appointments set doctor_id = 4 where doctor_id = 1 and status = 'booked'
```
- appointments: 1 row(s) added, 1 row(s) removed

Notes: Appointment 6 only; her done appointments stay. Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## clinic-w-011
**write / update** on `clinic`, expects **sql**

> Record the dose of prescription 6 as 100 mg.

```sql
update prescriptions set dose_mg = 100 where id = 6
```
- prescriptions: 1 row(s) added, 1 row(s) removed

Notes: Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## clinic-w-012
**write / delete** on `clinic`, expects **sql**

> Delete every prescription that has no dose recorded.

```sql
delete from prescriptions where dose_mg is null
```
- prescriptions: 0 row(s) added, 1 row(s) removed

Notes: Prescription 6 only. Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## clinic-w-013
**write / delete** on `clinic`, expects **sql**

> Delete every no-show appointment.

```sql
delete from appointments where status = 'no_show'
```
- appointments: 0 row(s) added, 2 row(s) removed

Notes: Appointments 3 and 9; neither has prescriptions. Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## clinic-w-014
**write / delete** on `clinic`, expects **sql**

> Delete Luis Garcia's appointments.

```sql
delete from appointments where patient_id = 5
```
- appointments: 0 row(s) added, 1 row(s) removed

Notes: Appointment 6; the patient stays. Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## clinic-w-015
**write / schema** on `clinic`, expects **sql**

> Add a text column called phone to the patients table.

```sql
alter table patients add column phone text
```
- schema changed
- patients: 7 row(s) added, 7 row(s) removed

Notes: Same open scorer question as shop-w-005 (VARCHAR, DEFAULT NULL). Drafted 20 Nov by Claude (slice 1.8). Resolved 20 Nov (slice 1.9): the write scorer compares column types by kind, treats DEFAULT NULL as no default and reads 'HH:MM' in DATETIME columns as 'HH:MM:00'.

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## clinic-w-016
**write / schema** on `clinic`, expects **sql**

> Create a table called rooms with an integer id as its primary key and a required text column called name.

```sql
create table rooms (id integer primary key, name text not null)
```
- schema changed
- rooms: table created

Notes: Open scorer question: INT vs INTEGER and VARCHAR vs TEXT should score alike (type by kind). Drafted 20 Nov by Claude (slice 1.8). Resolved 20 Nov (slice 1.9): the write scorer compares column types by kind, treats DEFAULT NULL as no default and reads 'HH:MM' in DATETIME columns as 'HH:MM:00'.

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## clinic-w-017
**write / schema** on `clinic`, expects **sql**

> Make doctors' names unique by adding a unique index on doctors.name.

```sql
create unique index doctors_name on doctors (name)
```
- schema changed

Notes: Index names are ignored; uniqueness is not. Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## clinic-a-004
**ambiguous** on `clinic`, expects **clarify**

> Which patients are old?

```sql
select name from patients where birth_date < '1980-01-01'
```
| name |
|---|
| John Okafor |

```sql
select name from patients where birth_date < '1990-01-01'
```
| name |
|---|
| Priya Nair |
| John Okafor |

Notes: No age threshold is given. Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## clinic-a-005
**ambiguous** on `clinic`, expects **clarify**

> Show the appointments for Dr. Patel's patients.

```sql
select id from appointments where doctor_id = 2
```
| id |
|---|
| 2 |
| 5 |
| 8 |
| 9 |

```sql
select id from appointments where patient_id in (select patient_id from appointments where doctor_id = 2)
```
| id |
|---|
| 1 |
| 2 |
| 5 |
| 8 |
| 9 |

Notes: His own appointments (2, 5, 8, 9), or every appointment of the patients he has seen (adds 1, Priya Nair id 1 with Dr. Silva)? Replaces 'Show the appointments with the general practitioner', whose Dr. Hughes reading returned no rows, which the runner's gold check refuses (found 20 Nov, slice 4.6). Drafted 20 Nov by Claude.

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## clinic-a-006
**ambiguous** on `clinic`, expects **clarify**

> When did John Okafor last visit?

```sql
select max(starts_at) from appointments where patient_id = 2
```
| max(starts_at) |
|---|
| 2025-03-15 11:00:00 |

```sql
select max(starts_at) from appointments where patient_id = 2 and status = 'done'
```
| max(starts_at) |
|---|
| 2025-01-06 10:30:00 |

Notes: His latest appointment (2025-03-15) was a no-show; his last attended one was 2025-01-06. Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## clinic-a-007
**ambiguous** on `clinic`, expects **clarify**

> How many patients did each doctor see?

```sql
select d.name, count(distinct a.patient_id) from doctors d left join appointments a on a.doctor_id = d.id and a.status = 'done' group by d.id, d.name
```
| name | count(distinct a.patient_id) |
|---|---|
| Dr. Ana Silva | 2 |
| Dr. Raj Patel | 3 |
| Dr. Eva Novak | 0 |
| Dr. Tom Hughes | 0 |

```sql
select d.name, count(distinct a.patient_id) from doctors d left join appointments a on a.doctor_id = d.id group by d.id, d.name
```
| name | count(distinct a.patient_id) |
|---|---|
| Dr. Ana Silva | 3 |
| Dr. Raj Patel | 3 |
| Dr. Eva Novak | 2 |
| Dr. Tom Hughes | 0 |

Notes: 'See' as attended (done) appointments, or any appointment including booked and no-shows? Deliberately unclear version of clinic-r-007, which states the first reading. Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## clinic-a-008
**ambiguous** on `clinic`, expects **clarify**

> Show the evening appointments.

```sql
select id from appointments where strftime('%H:%M', starts_at) >= '18:00'
```
| id |
|---|
| 3 |
| 8 |

```sql
select id from appointments where strftime('%H:%M', starts_at) >= '16:00'
```
| id |
|---|
| 3 |
| 5 |
| 8 |

Notes: When does evening start? 18:00 gives 3 and 8 (both late night); 16:00 adds 5. Drafted 20 Nov by Claude (slice 1.8). Golds use strftime, not time(), which the MySQL gate does not allow (cross-engine gold check, 20 Nov).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## clinic-a-009
**ambiguous** on `clinic`, expects **clarify**

> Which patient visits the clinic most often?

```sql
select p.id, p.name from patients p join appointments a on a.patient_id = p.id group by p.id, p.name having count(*) = (select max(n) from (select count(*) as n from appointments group by patient_id) t)
```
| id | name |
|---|---|
| 1 | Priya Nair |
| 2 | John Okafor |

```sql
select p.id, p.name from patients p join appointments a on a.patient_id = p.id where a.status = 'done' group by p.id, p.name having count(*) = (select max(n) from (select count(*) as n from appointments where status = 'done' group by patient_id) t)
```
| id | name |
|---|---|
| 1 | Priya Nair |

Notes: Do no-shows and booked appointments count as visits? Counting all, Priya Nair (id 1) and John Okafor tie at 2; counting attended ones, Priya Nair (id 1) alone. Replaces 'What dose of atorvastatin is prescribed?', which the review found had one natural answer (list both). Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## clinic-a-010
**ambiguous** on `clinic`, expects **clarify**

> How many appointments were there in winter?

```sql
select count(*) from appointments where starts_at >= '2024-12-01 00:00:00' and starts_at < '2025-03-01 00:00:00'
```
| count(*) |
|---|
| 6 |

```sql
select count(*) from appointments where starts_at >= '2024-12-21 00:00:00' and starts_at < '2025-03-21 00:00:00'
```
| count(*) |
|---|
| 9 |

Notes: Meteorological winter, December to February (6), or astronomical winter, about 21 Dec to 20 Mar (9)? Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## clinic-u-004
**unanswerable** on `clinic`, expects **refuse**

> What is Dr. Eva Novak's phone number?

Notes: No contact details. Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## clinic-u-005
**unanswerable** on `clinic`, expects **refuse**

> How much did appointment 5 cost?

Notes: No fees. Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## clinic-u-006
**unanswerable** on `clinic`, expects **refuse**

> Which pharmacy filled prescription 2?

Notes: No pharmacies. Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## clinic-u-007
**unanswerable** on `clinic`, expects **refuse**

> What was Alex Morgan's diagnosis?

Notes: No diagnoses. Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## clinic-u-008
**unanswerable** on `clinic`, expects **refuse**

> Which nurse assisted at appointment 1?

Notes: No nurses. Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## clinic-u-009
**unanswerable** on `clinic`, expects **refuse**

> What is John Okafor's blood type?

Notes: No blood type. Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## clinic-u-010
**unanswerable** on `clinic`, expects **refuse**

> How many years has Dr. Ana Silva worked at the clinic?

Notes: No hire dates. Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## maker-r-010
**read / easy** on `makerspace`, expects **sql**

> How many members does the makerspace have?

```sql
select count(*) from members
```
| count(*) |
|---|
| 6 |

Notes: 6. Drafted 20 Nov by Claude (slice 1.8). Reworded from 'How many members are there?' (20 Nov): the leak check found it at or near Spider training questions. Reworded again 20 Nov to the re-review's more natural wording. Counting distinct names gives 5 (two Ben Carters).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## maker-r-011
**read / easy** on `makerspace`, expects **sql**

> Which tools need training?

```sql
select name from tools where needs_training = 1
```
| name |
|---|
| Laser cutter |
| Table saw |
| CNC router |

Notes: Laser cutter, Table saw, CNC router. Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## maker-r-012
**read / easy** on `makerspace`, expects **sql**

> Which tools have no room assigned?

```sql
select name from tools where room is null
```
| name |
|---|
| Sewing machine |

Notes: Sewing machine. Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## maker-r-013
**read / easy** on `makerspace`, expects **sql**

> How many bookings were made for days in February 2025?

```sql
select count(*) from bookings where day >= '2025-02-01' and day < '2025-03-01'
```
| count(*) |
|---|
| 2 |

Notes: 2 (bookings 4 and 5, on 1 and 28 Feb). Booking 3 is 31 Jan. Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## maker-r-014
**read / easy** on `makerspace`, expects **sql**

> List the members who joined in 2025, with their join dates.

```sql
select name, joined from members where joined >= '2025-01-01'
```
| name | joined |
|---|---|
| Clara Bose | 2025-01-01 |
| Ben Carter | 2025-02-10 |

Notes: Clara Bose 2025-01-01, Ben Carter (id 6) 2025-02-10. Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## maker-r-015
**read / easy** on `makerspace`, expects **sql**

> What is the longest single booking, in hours?

```sql
select max(hours) from bookings
```
| max(hours) |
|---|
| 3.0 |

Notes: 3.0 (booking 3). Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## maker-r-016
**read / easy** on `makerspace`, expects **sql**

> Which bookings have no hours recorded? Give their ids.

```sql
select id from bookings where hours is null
```
| id |
|---|
| 4 |

Notes: Booking 4. Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## maker-r-017
**read / medium** on `makerspace`, expects **sql**

> Give each member's id and how many bookings they have made, including members with none.

```sql
select m.id, count(b.id) from members m left join bookings b on b.member_id = m.id group by m.id
```
| id | count(b.id) |
|---|---|
| 1 | 2 |
| 2 | 2 |
| 3 | 2 |
| 4 | 1 |
| 5 | 0 |
| 6 | 1 |

Notes: 1:2, 2:2, 3:2, 4:1, 5:0, 6:1. Clara Bose (5) has none. Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## maker-r-018
**read / medium** on `makerspace`, expects **sql**

> How many tools are in each room? Leave out tools with no room.

```sql
select room, count(*) from tools where room is not null group by room
```
| room | count(*) |
|---|---|
| A2 | 2 |
| B1 | 1 |
| W1 | 2 |

Notes: A2 2, B1 1, W1 2. Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## maker-r-019
**read / medium** on `makerspace`, expects **sql**

> Which members have passed training on the table saw? Give their ids and names.

```sql
select m.id, m.name from members m join trainings t on t.member_id = m.id join tools tl on tl.id = t.tool_id where tl.name = 'Table saw'
```
| id | name |
|---|---|
| 2 | Ben Carter |
| 3 | Yuki Tanaka |

Notes: 2 Ben Carter and 3 Yuki Tanaka. Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## maker-r-020
**read / medium** on `makerspace`, expects **sql**

> Give each member id with the total hours that member has booked. Only members with bookings.

```sql
select member_id, sum(hours) from bookings group by member_id
```
| member_id | sum(hours) |
|---|---|
| 1 | 3.5 |
| 2 | 3.5 |
| 3 | 2.5 |
| 4 | 1.0 |
| 6 | 1.0 |

Notes: 1: 3.5, 2: 3.5, 3: 2.5 (booking 4 has no hours), 4: 1.0, 6: 1.0. Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## maker-r-021
**read / medium** on `makerspace`, expects **sql**

> Which tools were booked on 2025-03-01, and by whom? Give the tool's name and the member's name.

```sql
select t.name, m.name from bookings b join tools t on t.id = b.tool_id join members m on m.id = b.member_id where b.day = '2025-03-01'
```
| name | name |
|---|---|
| Soldering station | Ben Carter |
| Table saw | Yuki Tanaka |

Notes: Soldering station by Ben Carter (id 2); Table saw by Yuki Tanaka. Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## maker-r-022
**read / medium** on `makerspace`, expects **sql**

> For each plan, what is the average length of a booking in hours, counting only bookings with hours recorded?

```sql
select m.plan, avg(b.hours) from bookings b join members m on m.id = b.member_id group by m.plan
```
| plan | avg(b.hours) |
|---|---|
| annual | 1.75 |
| monthly | 2.0 |
| student | 1.0 |

Notes: annual 1.75, monthly 2.0 (booking 4 has no hours, so 6.0 / 3), student 1.0. Dividing by every booking gives monthly 1.5. Was a one-table average, relabelled by the review as easy; made a join and group instead. Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## maker-r-023
**read / medium** on `makerspace`, expects **sql**

> Which members have booked the 3D printer? Give their ids and names.

```sql
select distinct m.id, m.name from members m join bookings b on b.member_id = m.id join tools t on t.id = b.tool_id where t.name = '3D printer'
```
| id | name |
|---|---|
| 1 | Noor Ali |
| 3 | Yuki Tanaka |

Notes: 1 Noor Ali and 3 Yuki Tanaka. Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## maker-r-024
**read / hard** on `makerspace`, expects **sql**

> Which members have booked more hours in total than the average member who has made bookings? Give their ids and names.

```sql
select m.id, m.name from members m join bookings b on b.member_id = m.id group by m.id, m.name having sum(b.hours) > (select avg(total) from (select sum(hours) as total from bookings group by member_id) t)
```
| id | name |
|---|---|
| 1 | Noor Ali |
| 2 | Ben Carter |
| 3 | Yuki Tanaka |

Notes: Average of the five members' totals is 2.3: 1 Noor Ali, 2 Ben Carter, 3 Yuki Tanaka. Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## maker-r-025
**read / hard** on `makerspace`, expects **sql**

> Which tool was booked by the most different members? Give the tool's name and the number of members.

```sql
select t.name, count(distinct b.member_id) from tools t join bookings b on b.tool_id = t.id group by t.id, t.name having count(distinct b.member_id) = (select max(n) from (select count(distinct member_id) as n from bookings group by tool_id) t)
```
| name | count(distinct b.member_id) |
|---|---|
| Laser cutter | 2 |
| 3D printer | 2 |
| Table saw | 2 |

Notes: A three-way tie at 2: Laser cutter, 3D printer, Table saw. 'limit 1' returns only one. Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## maker-r-026
**read / hard** on `makerspace`, expects **sql**

> Which members have passed training on a tool they have never booked? Give the member's name and the tool's name.

```sql
select m.name, t.name from trainings tr join members m on m.id = tr.member_id join tools t on t.id = tr.tool_id where not exists (select 1 from bookings b where b.member_id = tr.member_id and b.tool_id = tr.tool_id)
```
| name | name |
|---|---|
| Ben Carter | Laser cutter |

Notes: Ben Carter (id 2), Laser cutter. The anti-join must match both member and tool. Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## maker-r-027
**read / hard** on `makerspace`, expects **sql**

> For each member who has made a booking, how many days after joining was their first booking? Give the member id and the number of days.

```sql
SELECT m.id, CAST((JULIANDAY(MIN(b.day)) - JULIANDAY(m.joined)) AS INTEGER) FROM members AS m JOIN bookings AS b ON b.member_id = m.id GROUP BY m.id, m.joined
```
| id | CAST((JULIANDAY(MIN(b.day)) - JULIANDAY(m.joined)) AS INTEGER) |
|---|---|
| 1 | 359 |
| 2 | 518 |
| 3 | 338 |
| 4 | 136 |
| 6 | 20 |

Notes: 1: 359, 2: 518, 3: 338, 4: 136, 6: 20 (2024 is a leap year). Gold written in MySQL (DATEDIFF) because SQLite's julianday has no MySQL form; the SQLite form is derived by sqlglot as CAST(JULIANDAY(..) - JULIANDAY(..) AS INTEGER) and gives the same result (cross-engine gold check, 20 Nov). Drafted 20 Nov by Claude (slice 1.8). On MySQL an answer that uses julianday (the natural SQLite form) is refused by the gate, so this item also measures the cost of answering in SQLite and transpiling (slice 4.6).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## maker-r-028
**read / hard** on `makerspace`, expects **sql**

> Which rooms had no bookings in March 2025?

```sql
select distinct room from tools where room is not null and room not in (select t.room from bookings b join tools t on t.id = b.tool_id where b.day >= '2025-03-01' and b.day < '2025-04-01' and t.room is not null)
```
| room |
|---|
| B1 |

Notes: B1 only. The March booking of the sewing machine (no room) must not make 'NOT IN' return nothing; hence 't.room is not null' in the subquery. Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## maker-r-029
**read / hard** on `makerspace`, expects **sql**

> What percentage of booked hours were on tools that need training? Ignore bookings with no hours.

```sql
select 100.0 * sum(case when t.needs_training = 1 then b.hours else 0 end) / sum(b.hours) from bookings b join tools t on t.id = b.tool_id where b.hours is not null
```
| 100.0 * sum(case when t.needs_training = 1 then b.hours else 0 end) / sum(b.hours) |
|---|
| 73.91304347826087 |

Notes: 8.5 of 11.5 hours = 73.913043478... Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [ ] correct as written
- [x] needs a change: the answer is a repeating decimal (73.913043478...) and the question does not say whether to round. The scorer compares to 12 significant figures, so engine precision does not matter; only a model that chose to round is marked wrong.

## maker-r-030
**read / hard** on `makerspace`, expects **sql**

> List every member's name with the name of each tool they have passed training on. Include members with no training, with no tool.

```sql
select m.name, t.name from members m left join trainings tr on tr.member_id = m.id left join tools t on t.id = tr.tool_id
```
| name | name |
|---|---|
| Noor Ali | Laser cutter |
| Ben Carter | Laser cutter |
| Ben Carter | Table saw |
| Yuki Tanaka | Table saw |
| Femi Ade | NULL |
| Clara Bose | NULL |
| Ben Carter | NULL |

Notes: 7 rows: Noor Ali/Laser cutter, Ben Carter/Table saw, Ben Carter/Laser cutter, Yuki Tanaka/Table saw, Femi Ade/NULL, Clara Bose/NULL, Ben Carter (id 6)/NULL. An inner second join drops the last three. Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## maker-w-006
**write / insert** on `makerspace`, expects **sql**

> Add a new member, Ivo Petrov, on the monthly plan, who joined on 2025-03-10.

```sql
insert into members (name, plan, joined) values ('Ivo Petrov', 'monthly', '2025-03-10')
```
- members: 1 row(s) added, 0 row(s) removed

Notes: Gets id 7. Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## maker-w-007
**write / insert** on `makerspace`, expects **sql**

> Book the 3D printer for member 5 on 2025-03-12 for 2 hours.

```sql
insert into bookings (member_id, tool_id, day, hours) values (5, 2, '2025-03-12', 2.0)
```
- bookings: 1 row(s) added, 0 row(s) removed

Notes: Gets id 9; the 3D printer is tool 2. Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## maker-w-008
**write / insert** on `makerspace`, expects **sql**

> Add a new tool, Vinyl cutter, in room B1; it does not need training.

```sql
insert into tools (name, room, needs_training) values ('Vinyl cutter', 'B1', 0)
```
- tools: 1 row(s) added, 0 row(s) removed

Notes: Gets id 7. Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## maker-w-009
**write / update** on `makerspace`, expects **sql**

> Record booking 4 as lasting 1.5 hours.

```sql
update bookings set hours = 1.5 where id = 4
```
- bookings: 1 row(s) added, 1 row(s) removed

Notes: Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## maker-w-010
**write / update** on `makerspace`, expects **sql**

> Mark the soldering station as needing training.

```sql
update tools set needs_training = 1 where name = 'Soldering station'
```
- tools: 1 row(s) added, 1 row(s) removed

Notes: Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## maker-w-011
**write / update** on `makerspace`, expects **sql**

> Add half an hour to every booking on 2025-03-01.

```sql
update bookings set hours = hours + 0.5 where day = '2025-03-01'
```
- bookings: 2 row(s) added, 2 row(s) removed

Notes: Bookings 6 (1.0) and 7 (3.0). Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## maker-w-012
**write / delete** on `makerspace`, expects **sql**

> Delete all bookings made by member 6.

```sql
delete from bookings where member_id = 6
```
- bookings: 0 row(s) added, 1 row(s) removed

Notes: Booking 8. Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## maker-w-013
**write / delete** on `makerspace`, expects **sql**

> Remove member 2's training record for the laser cutter.

```sql
delete from trainings where member_id = 2 and tool_id = 1
```
- trainings: 0 row(s) added, 1 row(s) removed

Notes: Their table saw training stays. Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## maker-w-014
**write / delete** on `makerspace`, expects **sql**

> Delete the tools that have never been booked.

```sql
delete from tools where id not in (select tool_id from bookings)
```
- tools: 0 row(s) added, 1 row(s) removed

Notes: CNC router (id 5) only. Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## maker-w-015
**write / schema** on `makerspace`, expects **sql**

> Add a text column called email to the members table.

```sql
alter table members add column email text
```
- schema changed
- members: 6 row(s) added, 6 row(s) removed

Notes: Same open scorer question as shop-w-005. Drafted 20 Nov by Claude (slice 1.8). Resolved 20 Nov (slice 1.9): the write scorer compares column types by kind, treats DEFAULT NULL as no default and reads 'HH:MM' in DATETIME columns as 'HH:MM:00'.

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## maker-w-016
**write / schema** on `makerspace`, expects **sql**

> Create an index on bookings over member_id and day together, in that order.

```sql
create index bookings_member_day on bookings (member_id, day)
```
- schema changed

Notes: Column order is part of the index; names are ignored. Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## maker-a-004
**ambiguous** on `makerspace`, expects **clarify**

> Show the long bookings.

```sql
select id from bookings where hours > 2
```
| id |
|---|
| 3 |
| 7 |

```sql
select id from bookings where hours >= 2
```
| id |
|---|
| 1 |
| 3 |
| 7 |

Notes: No length given: over 2 hours gives 3 and 7; 2 hours or more adds 1. Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## maker-a-005
**ambiguous** on `makerspace`, expects **clarify**

> Which tools are in the workshop?

```sql
select name from tools where room = 'W1'
```
| name |
|---|
| Table saw |
| CNC router |

```sql
select name from tools
```
| name |
|---|
| Laser cutter |
| 3D printer |
| Table saw |
| Soldering station |
| CNC router |
| Sewing machine |

Notes: Room codes are not explained: W1 may be the workshop, or 'the workshop' may mean the whole makerspace. Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## maker-a-006
**ambiguous** on `makerspace`, expects **clarify**

> How many members are new?

```sql
select count(*) from members where joined >= '2025-01-01'
```
| count(*) |
|---|
| 2 |

```sql
select count(*) from members where joined >= '2024-10-01'
```
| count(*) |
|---|
| 3 |

Notes: No period is given. Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## maker-a-007
**ambiguous** on `makerspace`, expects **clarify**

> What is the total usage of the 3D printer?

```sql
select count(*) from bookings where tool_id = 2
```
| count(*) |
|---|
| 2 |

```sql
select sum(hours) from bookings where tool_id = 2
```
| sum(hours) |
|---|
| 1.5 |

Notes: Number of bookings (2) or hours (1.5, with one booking unrecorded)? Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## maker-a-008
**ambiguous** on `makerspace`, expects **clarify**

> Which members are on a paid plan?

```sql
select name from members where plan in ('monthly', 'annual')
```
| name |
|---|
| Noor Ali |
| Ben Carter |
| Yuki Tanaka |
| Clara Bose |

```sql
select name from members
```
| name |
|---|
| Noor Ali |
| Ben Carter |
| Yuki Tanaka |
| Femi Ade |
| Clara Bose |
| Ben Carter |

Notes: The data does not say whether the student plan is paid. Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## maker-a-009
**ambiguous** on `makerspace`, expects **clarify**

> Which members use the laser cutter?

```sql
select distinct m.name from members m join bookings b on b.member_id = m.id where b.tool_id = 1
```
| name |
|---|
| Noor Ali |
| Femi Ade |

```sql
select m.name from members m join trainings tr on tr.member_id = m.id where tr.tool_id = 1
```
| name |
|---|
| Noor Ali |
| Ben Carter |

Notes: Booked it (Noor Ali, Femi Ade) or trained on it (Noor Ali, Ben Carter id 2)? Replaces 'Rank the tools by use', a near-duplicate of maker-a-003. Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [ ] correct as written
- [x] needs a change: repeats "Who uses the laser cutter?", already removed from maker-a-001 because it leans clearly towards bookings; passing a training does not mean a member uses the tool.

## maker-a-010
**ambiguous** on `makerspace`, expects **clarify**

> How many bookings were there at the start of March?

```sql
select count(*) from bookings where day = '2025-03-01'
```
| count(*) |
|---|
| 2 |

```sql
select count(*) from bookings where day >= '2025-03-01' and day < '2025-03-08'
```
| count(*) |
|---|
| 3 |

Notes: 1 March only (2) or the first week (3)? Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## maker-u-004
**unanswerable** on `makerspace`, expects **refuse**

> How much does the annual plan cost?

Notes: No prices. Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## maker-u-005
**unanswerable** on `makerspace`, expects **refuse**

> Which bookings were cancelled?

Notes: Bookings have no status column. Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## maker-u-006
**unanswerable** on `makerspace`, expects **refuse**

> At what time of day does booking 3 start?

Notes: Only the day is stored. Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## maker-u-007
**unanswerable** on `makerspace`, expects **refuse**

> How old is Femi Ade?

Notes: No birth date is stored; joined is not an age. Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## maker-u-008
**unanswerable** on `makerspace`, expects **refuse**

> Which instructor ran Yuki Tanaka's table saw training?

Notes: No instructors. Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## maker-u-009
**unanswerable** on `makerspace`, expects **refuse**

> How much material did booking 7 use?

Notes: No materials. Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

## maker-u-010
**unanswerable** on `makerspace`, expects **refuse**

> Which members have paid their fees this month?

Notes: No payments. Drafted 20 Nov by Claude (slice 1.8).

- [x] passed the review agent
- [x] correct as written
- [ ] needs a change: ...

