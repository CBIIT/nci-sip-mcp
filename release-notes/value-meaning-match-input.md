# Value-meaning matches identify their input value

## Changes for users

Each `match_value_meanings` match now includes required `value`, the exact request string
that match answers. It comes from vmMatch's validated per-input grouping, not array position
or the matched item's label. Reordered groups, repeated values and successful unmatched
groups retain the correct identity. Unknown or unidentifiable groups remain errors.

Dictionary sample-value alignment uses the same match record and includes `value` too.
No additional upstream request or detail lookup is added.

## Upgrade

Clients with explicit response models should add required `value: string` to value-meaning
match records. Request arguments are unchanged. The published output schema and
specification include the new field.

## Security

No security fixes in this release. Input values are returned to the caller, not added to
diagnostic logs. Credentials and upstream access rules are unchanged.
