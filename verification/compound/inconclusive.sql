DELETE FROM orders WHERE status='cancelled' AND total=0; UPDATE orders SET total=total WHERE id IS NULL;
