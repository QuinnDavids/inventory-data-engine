{# Two rows of one batch must not disagree on its expiry date. #}
select * from {{ ref('dim_batch') }} where expiry_values > 1
