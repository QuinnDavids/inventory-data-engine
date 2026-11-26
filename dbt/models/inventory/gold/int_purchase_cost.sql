{# Cost actually paid, by purchase date (the average when a product was bought twice that day). #}
select product_key, movement_date as purchase_date, avg(unit_cost) as unit_cost
from {{ ref('fct_stock_movement') }}
where movement_type = 'purchase' and unit_cost is not null
group by product_key, movement_date
