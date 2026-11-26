{# Core helpers: nothing here knows about inventory. Where DuckDB and BigQuery spell something differently,
   a macro picks the right spelling for the target (adapter.dispatch: duckdb__x / bigquery__x). #}

{% macro in_businesses(col='business_id') -%}
{{ col }} in ({% for b in var('business_ids') %}'{{ b }}'{{ ', ' if not loop.last }}{% endfor %})
{%- endmacro %}

{# Stable key from several columns; null parts count as empty. Lower-case hex md5 on both targets. #}
{% macro key(parts) -%}
{{ return(adapter.dispatch('key', 'uspire_gold')(parts)) }}
{%- endmacro %}

{% macro default__key(parts) -%}
md5({% for p in parts %}coalesce(cast({{ p }} as varchar), ''){{ " || '|' || " if not loop.last }}{% endfor %})
{%- endmacro %}

{% macro bigquery__key(parts) -%}
to_hex(md5({% for p in parts %}coalesce(cast({{ p }} as string), ''){{ " || '|' || " if not loop.last }}{% endfor %}))
{%- endmacro %}

{# Whole days from date a to date b (b - a). #}
{% macro days_between(a, b) -%}
{{ return(adapter.dispatch('days_between', 'uspire_gold')(a, b)) }}
{%- endmacro %}

{% macro default__days_between(a, b) -%}date_diff('day', {{ a }}, {{ b }}){%- endmacro %}
{% macro bigquery__days_between(a, b) -%}date_diff({{ b }}, {{ a }}, day){%- endmacro %}

{# A date moved by n days (n may be negative). #}
{% macro add_days(d, n) -%}
{{ return(adapter.dispatch('add_days', 'uspire_gold')(d, n)) }}
{%- endmacro %}

{% macro default__add_days(d, n) -%}({{ d }} + ({{ n }})){%- endmacro %}
{% macro bigquery__add_days(d, n) -%}date_add({{ d }}, interval ({{ n }}) day){%- endmacro %}

{% macro type_double() -%}
{{ return(adapter.dispatch('type_double', 'uspire_gold')()) }}
{%- endmacro %}

{% macro default__type_double() -%}double{%- endmacro %}
{% macro bigquery__type_double() -%}float64{%- endmacro %}

{# Lower-case, trimmed, runs of whitespace collapsed to one space. #}
{% macro normalise_spaces(col) -%}
{{ return(adapter.dispatch('normalise_spaces', 'uspire_gold')(col)) }}
{%- endmacro %}

{% macro default__normalise_spaces(col) -%}lower(regexp_replace(trim({{ col }}), '\s+', ' ', 'g')){%- endmacro %}
{% macro bigquery__normalise_spaces(col) -%}lower(regexp_replace(trim({{ col }}), r'\s+', ' ')){%- endmacro %}

{# The distinct values of an expression in a group, as a sorted array. #}
{% macro sorted_distinct_array(expr) -%}
{{ return(adapter.dispatch('sorted_distinct_array', 'uspire_gold')(expr)) }}
{%- endmacro %}

{% macro default__sorted_distinct_array(expr) -%}list(distinct {{ expr }} order by {{ expr }}){%- endmacro %}
{% macro bigquery__sorted_distinct_array(expr) -%}array_agg(distinct {{ expr }} order by {{ expr }}){%- endmacro %}

{% macro all_true(col) -%}
{{ return(adapter.dispatch('all_true', 'uspire_gold')(col)) }}
{%- endmacro %}

{% macro default__all_true(col) -%}bool_and({{ col }}){%- endmacro %}
{% macro bigquery__all_true(col) -%}logical_and({{ col }}){%- endmacro %}
