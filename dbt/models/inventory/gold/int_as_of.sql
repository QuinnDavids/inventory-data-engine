{# "Now" for each business: the var as_of_date if set, otherwise its last movement or count date. #}
select
    business_id,
    {% if var('as_of_date') %}cast('{{ var('as_of_date') }}' as date){% else %}max(d){% endif %} as as_of_date
from (
    select business_id, movement_date as d from {{ ref('fct_stock_movement') }}
    union all
    select business_id, count_date as d from {{ ref('fct_stock_count') }}
) as dates
group by business_id
