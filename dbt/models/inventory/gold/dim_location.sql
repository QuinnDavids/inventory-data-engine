{% if target.type == 'bigquery' %}
with spellings as (
    select a.business_id, a.location_name, written
    from {{ ref('stg_location_alias') }} a
    cross join unnest(a.written_as) as written
),
written as (
    select business_id, location_name, array_agg(distinct written order by written) as written_as
    from spellings
    group by business_id, location_name
),
flags as (
    select business_id, location_name, {{ all_true('mapped') }} as all_spellings_on_word_list
    from {{ ref('stg_location_alias') }}
    group by business_id, location_name
)
select
    f.business_id || '|' || lower(f.location_name) as location_key,
    f.business_id,
    f.location_name,
    w.written_as,
    f.all_spellings_on_word_list
from flags f
join written w on w.business_id = f.business_id and w.location_name = f.location_name
{% else %}
select
    business_id || '|' || lower(location_name) as location_key,
    business_id,
    location_name,
    list_sort(list_distinct(flatten(list(written_as)))) as written_as,
    {{ all_true('mapped') }} as all_spellings_on_word_list
from {{ ref('stg_location_alias') }}
group by business_id, location_name
{% endif %}
