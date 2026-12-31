-- Inappropriately keeping just one record per customer loses sibling orders.
DELETE FROM orders WHERE id NOT IN (SELECT min(id) FROM orders GROUP BY customer_id);
