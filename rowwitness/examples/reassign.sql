-- A faulty backfill. Every order now belongs to an existing customer,
-- but some of the links are wrong. Row counts and FK checks still agree.
UPDATE orders SET customer_id = (SELECT min(id) FROM customer);
