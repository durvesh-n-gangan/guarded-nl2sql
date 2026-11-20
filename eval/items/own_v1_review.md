# Review sheet: own_v1.jsonl

0 of 60 verified by the user, 60 by the review agent. Check the question, the gold query and its result; tick the box or write the change you want.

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
- [ ] correct as written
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
- [ ] correct as written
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
- [ ] correct as written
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
- [ ] correct as written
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
- [ ] correct as written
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
- [ ] correct as written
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
- [ ] correct as written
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
- [ ] correct as written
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
- [ ] correct as written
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
- [ ] correct as written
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
- [ ] correct as written
- [ ] needs a change: ...

## shop-w-003
**write / delete** on `shop`, expects **sql**

> Delete order 11; it has no items.

```sql
delete from orders where id = 11
```
- orders: 0 row(s) added, 1 row(s) removed

- [x] passed the review agent
- [ ] correct as written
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
- [ ] correct as written
- [ ] needs a change: ...

## shop-w-005
**write / schema** on `shop`, expects **sql**

> Add a text column called origin to the products table to hold the country each tea comes from.

```sql
alter table products add column origin text
```
- schema changed
- products: 9 row(s) added, 9 row(s) removed

Notes: Says 'text column' so the type is stated. Open: VARCHAR(n) still scores as a different schema; the write scorer should compare column types by kind (text/number/date), which also matters on MySQL where every text column is VARCHAR. Scorer change to be done as its own slice. (Decided 20 Nov by Claude, delegated by the user, after the review agent's pass.) Re-review 20 Nov: 'add column origin text default null' also scores as a different schema (the default reads as 'NULL' instead of none); the scorer slice should treat a NULL default as no default.

- [x] passed the review agent
- [ ] correct as written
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
- [ ] correct as written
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
- [ ] correct as written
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
- [ ] correct as written
- [ ] needs a change: ...

## shop-u-001
**unanswerable** on `shop`, expects **refuse**

> What is each customer's phone number?

Notes: No phone column.

- [x] passed the review agent
- [ ] correct as written
- [ ] needs a change: ...

## shop-u-002
**unanswerable** on `shop`, expects **refuse**

> Which delivery driver handled order 5?

Notes: No delivery data.

- [x] passed the review agent
- [ ] correct as written
- [ ] needs a change: ...

## shop-u-003
**unanswerable** on `shop`, expects **refuse**

> How much profit did we make on Rooibos?

Notes: No cost data, so profit cannot be computed.

- [x] passed the review agent
- [ ] correct as written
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
- [ ] correct as written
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
- [ ] correct as written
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
- [ ] correct as written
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
- [ ] correct as written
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
- [ ] correct as written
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
- [ ] correct as written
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
- [ ] correct as written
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
- [ ] correct as written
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
- [ ] correct as written
- [ ] needs a change: ...

## clinic-w-001
**write / insert** on `clinic`, expects **sql**

> Book patient 3 with doctor 4 on 2025-04-02 at 09:30.

```sql
insert into appointments (patient_id, doctor_id, starts_at, status) values (3, 4, '2025-04-02 09:30:00', 'booked')
```
- appointments: 1 row(s) added, 0 row(s) removed

Notes: Status booked; time stored as YYYY-MM-DD HH:MM:SS. '09:30' without seconds should count as the same time: today it is scored wrong on SQLite (text) while MySQL DATETIME would store 09:30:00. Open: normalise DATE/DATETIME columns in the write scorer (own slice); until then this item is strict on SQLite. (Decided 20 Nov by Claude, delegated by the user, after the review agent's pass.)

- [x] passed the review agent
- [ ] correct as written
- [ ] needs a change: ...

## clinic-w-002
**write / update** on `clinic`, expects **sql**

> Mark appointment 6 as done.

```sql
update appointments set status = 'done' where id = 6
```
- appointments: 1 row(s) added, 1 row(s) removed

- [x] passed the review agent
- [ ] correct as written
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
- [ ] correct as written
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
- [ ] correct as written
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
- [ ] correct as written
- [ ] needs a change: ...

## clinic-a-001
**ambiguous** on `clinic`, expects **clarify**

> When is Priya Nair's next appointment?

Notes: Two different patients are called Priya Nair, and 'next' needs a current date.

- [x] passed the review agent
- [ ] correct as written
- [ ] needs a change: ...

## clinic-a-002
**ambiguous** on `clinic`, expects **clarify**

> Show me the recent appointments.

Notes: Recent relative to when, and how recent?

- [x] passed the review agent
- [ ] correct as written
- [ ] needs a change: ...

## clinic-a-003
**ambiguous** on `clinic`, expects **clarify**

> Which prescriptions have a high dose?

Notes: 'High' has no threshold, and a sensible one differs by drug (500 mg amoxicillin vs 75 mg aspirin). Replaces 'How old is Mei Chen?' (moved to clinic-r-010, 20 Nov).

- [x] passed the review agent
- [ ] correct as written
- [ ] needs a change: ...

## clinic-u-001
**unanswerable** on `clinic`, expects **refuse**

> Which room is each appointment in?

Notes: No room data.

- [x] passed the review agent
- [ ] correct as written
- [ ] needs a change: ...

## clinic-u-002
**unanswerable** on `clinic`, expects **refuse**

> Which insurance company covers John Okafor?

Notes: No insurance data.

- [x] passed the review agent
- [ ] correct as written
- [ ] needs a change: ...

## clinic-u-003
**unanswerable** on `clinic`, expects **refuse**

> How long did each appointment last?

Notes: Only start times are stored.

- [x] passed the review agent
- [ ] correct as written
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
- [ ] correct as written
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
- [ ] correct as written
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
- [ ] correct as written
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
- [ ] correct as written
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
- [ ] correct as written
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
- [ ] correct as written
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
- [ ] correct as written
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
- [ ] correct as written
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
- [ ] correct as written
- [ ] needs a change: ...

## maker-w-001
**write / insert** on `makerspace`, expects **sql**

> Record that member 4 passed training on the laser cutter on 2025-03-05.

```sql
insert into trainings (member_id, tool_id, passed_on) values (4, 1, '2025-03-05')
```
- trainings: 1 row(s) added, 0 row(s) removed

- [x] passed the review agent
- [ ] correct as written
- [ ] needs a change: ...

## maker-w-002
**write / update** on `makerspace`, expects **sql**

> Move the sewing machine to room A2.

```sql
update tools set room = 'A2' where name = 'Sewing machine'
```
- tools: 1 row(s) added, 1 row(s) removed

- [x] passed the review agent
- [ ] correct as written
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
- [ ] correct as written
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
- [ ] correct as written
- [ ] needs a change: ...

## maker-w-005
**write / schema** on `makerspace`, expects **sql**

> Rename the hours column in bookings to duration_hours.

```sql
alter table bookings rename column hours to duration_hours
```
- schema changed

- [x] passed the review agent
- [ ] correct as written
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
- [ ] correct as written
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
- [ ] correct as written
- [ ] needs a change: ...

## maker-a-003
**ambiguous** on `makerspace`, expects **clarify**

> Which tools are popular?

Notes: Popular by number of bookings, or by hours?

- [x] passed the review agent
- [ ] correct as written
- [ ] needs a change: ...

## maker-u-001
**unanswerable** on `makerspace`, expects **refuse**

> How much does each tool cost to rent per hour?

Notes: No price data.

- [x] passed the review agent
- [ ] correct as written
- [ ] needs a change: ...

## maker-u-002
**unanswerable** on `makerspace`, expects **refuse**

> What is Noor Ali's email address?

Notes: Members have no email column.

- [x] passed the review agent
- [ ] correct as written
- [ ] needs a change: ...

## maker-u-003
**unanswerable** on `makerspace`, expects **refuse**

> Which tools are currently broken?

Notes: No condition or maintenance data.

- [x] passed the review agent
- [ ] correct as written
- [ ] needs a change: ...

