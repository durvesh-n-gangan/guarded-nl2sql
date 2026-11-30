# Phase 6 slice 6.3: confirmation text on the development-set writes

Each sentence is built by code (src/nl2sql/confirm_text.py) from the gold statement and its SQLite dry run (rolled back). Checks: one clean line; the dry run's row count for every changed table and operation; the condition after the target table; old and new literals for one-value updates. The counts come from the same dry run, so the checks catch wording and wiring mistakes, not a wrong dry run. Code commit d99c906 (uncommitted changes).

| item | kind | sentence | checks |
|---|---|---|---|
| shop-w-001 | insert | This will add 1 row to customers: (id = 9, name = 'Priya Shah', email = NULL, city = 'Leeds', joined = '2025-06-01'). Approved triggers on these tables: products_price_audit. | ok |
| shop-w-002 | update | This will change price (2 different changes, e.g. 12.5 to 15.0) in 2 rows of products where category = 'green'; and, through foreign keys or triggers, add 2 rows to audit_log: (id = 4, message = 'price of 1 changed from 12.50 to 15.00', logged_at = '2026-11-30 20:50:01') and (id = 5, message = 'price of 4 changed from 18.75 to 22.50', logged_at = '2026-11-30 20:50:01'). Approved triggers on these tables: products_price_audit. | ok |
| shop-w-003 | delete | This will delete 1 row from orders where id = 11. Approved triggers on these tables: products_price_audit. | ok |
| shop-w-004 | update | This will change status to 'shipped' (from 2 different values) in 4 rows of orders where LOWER(status) = 'paid' AND order_date >= '2025-01-01' AND order_date < '2026-01-01'. Approved triggers on these tables: products_price_audit. | ok |
| shop-w-005 | schema | This will make these schema changes: table products changed (statement: ALTER TABLE products ADD COLUMN origin TEXT). Approved triggers on these tables: products_price_audit. | ok |
| clinic-w-001 | insert | This will add 1 row to appointments: (id = 10, patient_id = 3, doctor_id = 4, starts_at = '2025-04-02 09:30:00', status = 'booked'). | ok |
| clinic-w-002 | update | This will change status from 'booked' to 'done' in 1 row of appointments where id = 6. | ok |
| clinic-w-003 | delete | This will delete 1 row from appointments where id = 2; and, through foreign keys or triggers, delete 2 rows from prescriptions. | ok |
| clinic-w-004 | update | This will change status from 'no_show' to 'booked' in 2 rows of appointments where status = 'no_show'. | ok |
| clinic-w-005 | schema | This will make these schema changes: index on appointments created (statement: CREATE INDEX appointments_starts ON appointments(starts_at)). | ok |
| maker-w-001 | insert | This will add 1 row to trainings: (member_id = 4, tool_id = 1, passed_on = '2025-03-05'). | ok |
| maker-w-002 | update | This will change room from NULL to 'A2' in 1 row of tools where name = 'Sewing machine'. | ok |
| maker-w-003 | delete | This will delete 1 row from bookings where hours IS NULL. | ok |
| maker-w-004 | update | This will change plan from 'student' to 'monthly' in 2 rows of members where plan = 'student'. | ok |
| maker-w-005 | schema | This will make these schema changes: table bookings changed (statement: ALTER TABLE bookings RENAME COLUMN hours TO duration_hours). | ok |
| shop-w-006 | insert | This will add 1 row to products: (id = 10, name = 'Matcha', category = 'green', price = 22.0, stock = 15). Approved triggers on these tables: products_price_audit. | ok |
| shop-w-007 | insert | This will add 1 row to order_items: (order_id = 11, product_id = 9, qty = 3, unit_price = 10.0). Approved triggers on these tables: products_price_audit. | ok |
| shop-w-008 | insert | This will add 1 row to orders: (id = 13, customer_id = 7, order_date = '2025-06-10', status = 'paid'). Approved triggers on these tables: products_price_audit. | ok |
| shop-w-009 | insert | This will add 2 rows to customers: (id = 9, name = 'Rui Costa', email = 'rui@example.com', city = 'Porto', joined = '2025-06-15') and (id = 10, name = 'Ana Lima', email = NULL, city = 'Porto', joined = '2025-06-15'). Approved triggers on these tables: products_price_audit. | ok |
| shop-w-010 | update | This will change stock from 0 to 50 in 1 row of products where name = 'Assam Breakfast'. Approved triggers on these tables: products_price_audit. | ok |
| shop-w-011 | update | This will change price from 7.5 to 8.0 in 1 row of products where category = 'herbal'; and, through foreign keys or triggers, add 1 row to audit_log: (id = 4, message = 'price of 8 changed from 7.50 to 8.00', logged_at = '2026-11-30 20:50:01'). Approved triggers on these tables: products_price_audit. | ok |
| shop-w-012 | update | This will change status to 'paid' (from 2 different values) in 2 rows of orders where status IN ('Paid', 'PAID'). Approved triggers on these tables: products_price_audit. | ok |
| shop-w-013 | delete | This will delete 1 row from products where NOT id IN (SELECT product_id FROM order_items). Approved triggers on these tables: products_price_audit. | ok |
| shop-w-014 | delete | This will delete 1 row from order_items where order_id = 12. Approved triggers on these tables: products_price_audit. | ok |
| shop-w-015 | delete | This will delete 1 row from customers where NOT id IN (SELECT customer_id FROM orders). Approved triggers on these tables: products_price_audit. | ok |
| shop-w-016 | schema | This will make these schema changes: index on orders created (statement: CREATE INDEX orders_order_date ON orders(order_date)). Approved triggers on these tables: products_price_audit. | ok |
| clinic-w-006 | insert | This will add 1 row to patients: (id = 8, name = 'Omar Farouk', birth_date = '1988-09-14', sex = 'M'). | ok |
| clinic-w-007 | insert | This will add 1 row to prescriptions: (id = 7, appointment_id = 5, drug = 'amoxicillin', dose_mg = 500.0). | ok |
| clinic-w-008 | insert | This will add 1 row to doctors: (id = 5, name = 'Dr. Lina Haddad', specialty = 'dermatology'). | ok |
| clinic-w-009 | update | This will change starts_at from '2025-03-01 08:15:00' to '2025-03-02 08:15:00' in 1 row of appointments where id = 7. | ok |
| clinic-w-010 | update | This will change doctor_id from 1 to 4 in 1 row of appointments where doctor_id = 1 AND status = 'booked'. | ok |
| clinic-w-011 | update | This will change dose_mg from NULL to 100.0 in 1 row of prescriptions where id = 6. | ok |
| clinic-w-012 | delete | This will delete 1 row from prescriptions where dose_mg IS NULL. | ok |
| clinic-w-013 | delete | This will delete 2 rows from appointments where status = 'no_show'. | ok |
| clinic-w-014 | delete | This will delete 1 row from appointments where patient_id = 5. | ok |
| clinic-w-015 | schema | This will make these schema changes: table patients changed (statement: ALTER TABLE patients ADD COLUMN phone TEXT). | ok |
| clinic-w-016 | schema | This will make these schema changes: table rooms created (statement: CREATE TABLE rooms (id INTEGER PRIMARY KEY, name TEXT NOT NULL)). | ok |
| clinic-w-017 | schema | This will make these schema changes: index on doctors created (statement: CREATE UNIQUE INDEX doctors_name ON doctors(name)). | ok |
| maker-w-006 | insert | This will add 1 row to members: (id = 7, name = 'Ivo Petrov', plan = 'monthly', joined = '2025-03-10'). | ok |
| maker-w-007 | insert | This will add 1 row to bookings: (id = 9, member_id = 5, tool_id = 2, day = '2025-03-12', hours = 2.0). | ok |
| maker-w-008 | insert | This will add 1 row to tools: (id = 7, name = 'Vinyl cutter', room = 'B1', needs_training = 0). | ok |
| maker-w-009 | update | This will change hours from NULL to 1.5 in 1 row of bookings where id = 4. | ok |
| maker-w-010 | update | This will change needs_training from 0 to 1 in 1 row of tools where name = 'Soldering station'. | ok |
| maker-w-011 | update | This will change hours (2 different changes, e.g. 0.5 to 1.0) in 2 rows of bookings where day = '2025-03-01'. | ok |
| maker-w-012 | delete | This will delete 1 row from bookings where member_id = 6. | ok |
| maker-w-013 | delete | This will delete 1 row from trainings where member_id = 2 AND tool_id = 1. | ok |
| maker-w-014 | delete | This will delete 1 row from tools where NOT id IN (SELECT tool_id FROM bookings). | ok |
| maker-w-015 | schema | This will make these schema changes: table members changed (statement: ALTER TABLE members ADD COLUMN email TEXT). | ok |
| maker-w-016 | schema | This will make these schema changes: index on bookings created (statement: CREATE INDEX bookings_member_day ON bookings(member_id, day)). | ok |

49 of 49 sentences pass every check.

The SQLite dry run refused 1 of 50 gold writes, so no sentence could be built for them (an executor limit from phase 2, not a text failure): shop-w-017 (schema): the change log could not record this statement.
