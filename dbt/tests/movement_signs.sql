{# Stock goes the right way: purchases and incoming legs add; sales, waste and outgoing legs take away. #}
select * from {{ ref('fct_stock_movement') }}
where (movement_type = 'purchase' and qty_base_unit <= 0)
   or (movement_type in ('sale', 'waste') and qty_base_unit >= 0)
   or (movement_type = 'transfer' and ((leg = 'out' and qty_base_unit >= 0) or (leg = 'in' and qty_base_unit <= 0) or leg is null))
   or (movement_type <> 'transfer' and leg is not null)
