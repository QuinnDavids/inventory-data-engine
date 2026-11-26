{# A transfer moves stock, it does not make or lose any: legs out and in cancel for every product. #}
select business_id, product_key, sum(qty_base_unit) as net
from {{ ref('fct_stock_movement') }}
where movement_type = 'transfer'
group by business_id, product_key
having abs(sum(qty_base_unit)) > 1e-9
