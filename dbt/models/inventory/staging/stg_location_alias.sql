{# Every location spelling in clean, and the location it is (pack word list: seeds/inventory_location_words.csv).
   A spelling not on the list is its own location and shows as mapped = false. Nothing is guessed. #}
with written as (
    select business_id, location from {{ source('clean', 'stock_movement') }} where {{ in_businesses() }}
    union all
    select business_id, location from {{ source('clean', 'stock_count') }} where {{ in_businesses() }}
),
spellings as (
    select
        business_id,
        {{ normalise_spaces('location') }} as written_norm,
        {{ sorted_distinct_array('trim(location)') }} as written_as
    from written
    where location is not null and trim(location) <> ''
    group by business_id, written_norm
)
select
    s.business_id,
    s.written_as,
    s.written_norm,
    coalesce(w.canonical, upper(left(s.written_norm, 1)) || substr(s.written_norm, 2)) as location_name,
    w.canonical is not null as mapped
from spellings s
left join {{ ref('inventory_location_words') }} w on w.alias = s.written_norm
