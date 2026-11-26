select
    {{ key(['m.business_id', 'm.source_file_hash', 'm.sheet', 'm.source_row', 'm.leg']) }} as movement_id,
    m.business_id,
    m.business_id || '|' || m.variant_id as product_key,
    m.variant_id,
    coalesce(nullif(upper(trim(m.batch_no)), ''), '') as batch_no,
    m.expiry_date,
    case when a.location_name is not null then m.business_id || '|' || lower(a.location_name) end as location_key,
    m.date as movement_date,
    m.movement_type,
    m.leg,
    m.qty_base_unit,
    m.unit_cost,
    m.unit_price,
    m.supplier,
    m.reason,
    m.source_file_hash,
    m.sheet,
    m.source_row,
    m.run_id,
    m.mapping_version
from {{ source('clean', 'stock_movement') }} m
left join {{ ref('stg_location_alias') }} a
    on a.business_id = m.business_id and a.written_norm = {{ normalise_spaces('m.location') }}
where {{ in_businesses('m.business_id') }}
