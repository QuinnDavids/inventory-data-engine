select product_key, effective_date, cost_price, selling_price
from {{ ref('stg_price_history') }}
