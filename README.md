# th-vat-index

A static search index of Thailand's VAT registrants (juristic persons only), built once a month from the Revenue
Department's open data and served by GitHub Pages. No server: a page reads small JSON files.

- Source: [รายชื่อผู้ประกอบการจดทะเบียนภาษีมูลค่าเพิ่ม](https://data.rd.go.th/dataset/vat_taxpayeraddress_10_01) — กรมสรรพากร, licence Open Data Common
- Served at: `https://nuttanonkt.github.io/th-vat-index/` (`meta.json`, `t/…`, `n/…`, `b/…`)
- Natural persons are not included (a natural person's tax ID is their citizen ID) — see the top of `build.py` for
  exactly who is left out

## Files

| Path | What |
|---|---|
| `meta.json` | build date, counts, the keys of the shards, the words the name index leaves out |
| `t/<digits>.json` | by tax ID: `{tin: [name, branches_total, [branch…]]}` — the shard is the longest key of `meta.t` the tax ID starts with; at most 50 branches inline |
| `b/<tin>.json` | every branch of a registrant with more than 50 |
| `n/<hex>.json` | by name: `[[name, tin, province, branches_total]…]` of registrants one of whose name words starts with the key (`hex` = the key's UTF-16 code units; `…_.json` = words that are exactly the key) |

A branch is `[branch_no, establishment_name, address_line, tambon, amphur, province, postcode, approved]`.

## Build

```
curl -R -O https://data.rd.go.th/datafiles/vat/VAT_TaxpayerAddress_01.csv
curl -R -O https://data.rd.go.th/datafiles/vat/VAT_TaxpayerAddress_02.csv
python3 build.py VAT_TaxpayerAddress_01.csv VAT_TaxpayerAddress_02.csv --out site --check
```

`.github/workflows/build.yml` does this on the 16th of every month (and on demand) and publishes `site/` to Pages.
The data itself is not committed.
