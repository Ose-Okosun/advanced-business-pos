GRANT SELECT, INSERT, UPDATE ON shop.* TO 'shop_app'@'%';
FLUSH PRIVILEGES;
GRANT DELETE ON shop.products TO 'shop_app'@'%';
GRANT DELETE ON shop.product_packs TO 'shop_app'@'%';
FLUSH PRIVILEGES;
