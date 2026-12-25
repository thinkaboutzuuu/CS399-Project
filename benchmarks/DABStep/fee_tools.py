"""Deterministic fee-rule functions derived from DABStep manual and data shape.

No benchmark question IDs, reference answers, or benchmark-specific cases.
Assumptions: empty rule arrays act as unrestricted (observed list encoding);
closed ranges include endpoints, strict < and > exclude them; monthly
merchant totals use all payments in the supplied data; multiple applicable
fees are additive. These are explicit modeling assumptions, not clinical or
financial advice.
"""
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal as D
import json
import re


def boolean(value):
    if value is None or value == "":
        return None
    if value in (True, 1, "True", "true", "1"):
        return True
    if value in (False, 0, "False", "false", "0"):
        return False
    raise ValueError(f"Unrecognized boolean representation: {type(value).__name__}")


def list_matches(rule, value):
    if value is None:
        return True
    if rule is None or rule == "":
        return True
    values = json.loads(rule) if isinstance(rule, str) else rule
    if not isinstance(values, list):
        raise ValueError("Expected rule array")
    return not values or value in values


def scalar_matches(rule, value):
    return value is None or rule is None or rule == "" or rule == value


def parse_num(text):
    text = str(text).strip().lower().replace("%", "")
    return D(text[:-1])*({"k":D(1000),"m":D(1000000)}[text[-1]]) if text[-1:] in {"k","m"} else D(text)


def band_matches(band, value):
    if band is None or band == "" or value is None:
        return True
    b = str(band)
    if b.startswith("<"):
        return value < parse_num(b[1:])
    if b.startswith(">"):
        return value > parse_num(b[1:])
    if "-" in b:
        lo, hi = b.split("-", 1)
        return parse_num(lo) <= value <= parse_num(hi)
    return value == parse_num(b)


def capture_matches(rule, value):
    if value is None or rule is None or rule == "":
        return True
    if str(rule) in {"manual", "immediate"}:
        return str(rule) == str(value)
    try:
        return band_matches(rule, D(str(value)))
    except Exception:
        return False


def matches(rule, *, card_scheme=None, account_type=None, mcc=None, capture_delay=None,
            is_credit=None, aci=None, intracountry=None, monthly_volume=None, monthly_fraud_rate=None):
    if not scalar_matches(rule["card_scheme"],card_scheme): return False
    if not list_matches(rule["account_type"],account_type): return False
    if not list_matches(rule["merchant_category_code"],mcc): return False
    if not capture_matches(rule["capture_delay"],capture_delay): return False
    if not scalar_matches(boolean(rule["is_credit"]),is_credit): return False
    if not list_matches(rule["aci"],aci): return False
    if not scalar_matches(boolean(rule["intracountry"]),intracountry): return False
    if not band_matches(rule["monthly_volume"],monthly_volume): return False
    if not band_matches(rule["monthly_fraud_level"],monthly_fraud_rate): return False
    return True


def query_rows(db, sql, params=()):
    cur=db.execute(sql,params)
    cols=[d[0] for d in cur.description]
    return [dict(zip(cols,row)) for row in cur.fetchall()]


def hypothetical(db, *, card_scheme=None, account_type=None, mcc=None, mcc_description=None,
                 capture_delay=None, is_credit=None, aci=None, intracountry=None, amount_eur=None):
    if mcc_description is not None:
        found=query_rows(db,"SELECT mcc FROM merchant_category_codes WHERE lower(trim(description))=lower(trim(?))",(mcc_description,))
        codes={r["mcc"] for r in found}
        if len(codes)!=1: raise ValueError(f"MCC description matched {len(codes)} distinct codes; use exact MCC")
        code=next(iter(codes))
        if mcc is not None and mcc!=code: raise ValueError("MCC code and description conflict")
        mcc=code
    rules=[r for r in query_rows(db,"SELECT * FROM fees") if matches(r,card_scheme=card_scheme,account_type=account_type,mcc=mcc,capture_delay=capture_delay,is_credit=is_credit,aci=aci,intracountry=intracountry)]
    result={"fee_ids":sorted(r["ID"] for r in rules),"rule_count":len(rules),"mcc":mcc,
            "interpretation":"Rules matching specified characteristics, unspecified criteria left unrestricted; null and empty rule arrays unrestricted."}
    if amount_eur is not None:
        amount=D(str(amount_eur))
        if not amount.is_finite() or amount < 0: raise ValueError("Amount must be a finite nonnegative EUR value")
        fees=[D(str(r["fixed_amount"]))+D(str(r["rate"]))*amount/D(10000) for r in rules]
        result.update(amount_eur=str(amount),mean_fee_eur=str(sum(fees)/len(fees)) if fees else None,
                      min_fee_eur=str(min(fees)) if fees else None,max_fee_eur=str(max(fees)) if fees else None)
    return result


def actual(db, *, merchant, year, start_day=1, end_day=None, card_scheme_override=None,
           account_type_override=None, mcc_override=None, capture_delay_override=None,
           aci_override=None, override_fraud_only=False, rate_change_fee_id=None, new_rate=None):
    if (rate_change_fee_id is None) != (new_rate is None):
        raise ValueError("Provide both rate_change_fee_id and new_rate.")
    if new_rate is not None and (not D(str(new_rate)).is_finite() or D(str(new_rate)) < 0):
        raise ValueError("New rate must be finite and nonnegative.")
    # The rule volume/fraud criteria refer to complete natural months.
    maxday=(date(year+1,1,1)-date(year,1,1)).days
    end_day=maxday if end_day is None else end_day
    if not 1<=start_day<=end_day<=maxday: raise ValueError("Invalid inclusive calendar day range")
    profiles=query_rows(db,"SELECT * FROM merchant_data WHERE merchant=?",(merchant,))
    if len(profiles)!=1: raise ValueError("Merchant must match one profile")
    profile=profiles[0]
    account=account_type_override if account_type_override is not None else profile["account_type"]
    mcc=mcc_override if mcc_override is not None else profile["merchant_category_code"]
    capture=capture_delay_override if capture_delay_override is not None else profile["capture_delay"]
    month_expr="CAST(strftime('%m',date(printf('%04d-01-01',year),printf('+%d days',day_of_year-1))) AS INTEGER)"
    monthly=query_rows(db,f"""SELECT {month_expr} AS month,
        SUM(CAST(ROUND(eur_amount*100) AS INTEGER)) AS total_cents,
        SUM(CASE WHEN lower(CAST(has_fraudulent_dispute AS TEXT)) IN ('true','1')
                 THEN CAST(ROUND(eur_amount*100) AS INTEGER) ELSE 0 END) AS fraud_cents
        FROM payments WHERE merchant=? AND year=? GROUP BY month""",(merchant,year))
    month_stats={r["month"]:(D(r["total_cents"])/100,
        D(100)*D(r["fraud_cents"])/D(r["total_cents"]) if r["total_cents"] else None) for r in monthly}
    tx=query_rows(db,f"""SELECT {month_expr} AS month,card_scheme,is_credit,aci,
        issuing_country=acquirer_country AS intracountry,
        lower(CAST(has_fraudulent_dispute AS TEXT)) IN ('true','1') AS fraud,COUNT(*) AS n,
        SUM(CAST(ROUND(eur_amount*100) AS INTEGER)) AS cents
        FROM payments WHERE merchant=? AND year=? AND day_of_year BETWEEN ? AND ?
        GROUP BY month,card_scheme,is_credit,aci,intracountry,fraud""",(merchant,year,start_day,end_day))
    rules=query_rows(db,"SELECT * FROM fees")
    if rate_change_fee_id is not None and not any(r["ID"]==rate_change_fee_id for r in rules):
        raise ValueError("Fee ID not found.")
    relevant=[r for r in rules if matches(r,account_type=account,mcc=mcc,capture_delay=capture)]
    fee_ids=set()
    total=D(0); original_rate_total=D(0); fraud_fee=D(0); covered=0; total_tx=0
    by_scheme=defaultdict(lambda:{"payments":0,"fee_eur":D(0)})
    unmatched=0
    for g in tx:
        scheme=card_scheme_override or g["card_scheme"]
        effective_aci=aci_override if aci_override is not None and (g["fraud"] or not override_fraud_only) else g["aci"]
        total_tx+=g["n"]
        volume,fraud=month_stats[g["month"]]
        applied=[r for r in relevant if matches(r,card_scheme=scheme,account_type=account,mcc=mcc,
                   capture_delay=capture,is_credit=boolean(g["is_credit"]),aci=effective_aci,
                   intracountry=boolean(g["intracountry"]),monthly_volume=volume,monthly_fraud_rate=fraud)]
        old_cost=sum((D(str(r["fixed_amount"]))*g["n"]+D(str(r["rate"]))*D(g["cents"])/D(1000000) for r in applied),D(0))
        cost=sum((D(str(r["fixed_amount"]))*g["n"]+D(str(new_rate if r["ID"]==rate_change_fee_id else r["rate"]))*D(g["cents"])/D(1000000) for r in applied),D(0))
        original_rate_total+=old_cost
        total+=cost
        if g["fraud"]: fraud_fee+=cost
        if applied:
            covered+=g["n"]; fee_ids.update(r["ID"] for r in applied)
        else:
            unmatched+=g["n"]
        by_scheme[scheme]["payments"]+=g["n"]
        by_scheme[scheme]["fee_eur"]+=cost
    return {"merchant":merchant,"year":year,"inclusive_day_range":[start_day,end_day],"payments":total_tx,
            "payments_with_matching_fee":covered,"payments_without_matching_fee":unmatched,
            "fee_ids":sorted(fee_ids),"fee_rule_count":len(fee_ids),"total_fee_eur":str(total),
            "fraudulent_transactions_fee_eur":str(fraud_fee),
            "total_with_original_rates_eur":str(original_rate_total),
            "rate_change_delta_eur":str(total-original_rate_total),
            "by_scheme":{k:{"payments":v["payments"],"fee_eur":str(v["fee_eur"])} for k,v in sorted(by_scheme.items())},
            "monthly_stats":{str(m):{"volume_eur":str(v),"fraud_rate_pct":str(f) if f is not None else None} for m,(v,f) in month_stats.items()},
            "assumptions":"Rule arrays [] and null unrestricted; full natural month merchant volume; inclusive range endpoints; matching rules additive; no exclusion of refused payments unless separately requested."}



def payment_summary(db, *, group_by=(), filters=None, year=None, start_day=None,
                    end_day=None, sort_by="payment_count", descending=True, limit=30):
    """Compute count and volume metrics on the same requested source population."""
    dimensions={"merchant","card_scheme","ip_country","issuing_country","acquirer_country",
                "device_type","shopper_interaction","aci","is_credit","year","day_of_year","month"}
    metrics={"payment_count","payment_volume_eur","fraud_count","fraud_volume_eur","fraud_rate_pct"}
    if not 1<=limit<=100 or sort_by not in metrics: raise ValueError("Invalid sort metric or limit")
    if len(set(group_by))!=len(group_by) or not set(group_by)<=dimensions:
        raise ValueError(f"Unknown payment grouping. Use {sorted(dimensions)}")
    if (start_day is not None or end_day is not None) and year is None: raise ValueError("Specify calendar year with day filters")
    if start_day is not None and end_day is not None and start_day>end_day: raise ValueError("Invalid day range")
    expr={"month":"CAST(strftime('%m',date(printf('%04d-01-01',year),printf('+%d days',day_of_year-1))) AS INTEGER)"}
    group_expr=[expr.get(x,f'"{x}"') for x in group_by]
    where=[]; params=[]
    for field,values in (filters or {}).items():
        if field not in dimensions: raise ValueError(f"Unknown payment filter {field}")
        if not isinstance(values,list) or not values: raise ValueError("Each filter must have one or more values")
        where.append(expr.get(field,f'"{field}"')+" IN ("+",".join("?" for _ in values)+")")
        params.extend(int(v) if field in ("year","month","day_of_year") else v for v in values)
    for field,op,value in (("year","=",year),("day_of_year",">=",start_day),("day_of_year","<=",end_day)):
        if value is not None: where.append(f"{field} {op} ?"); params.append(value)
    prefix=", ".join(f'{e} AS "{name}"' for e,name in zip(group_expr,group_by))
    fraud="lower(CAST(has_fraudulent_dispute AS TEXT)) IN ('true','1')"
    sql="SELECT "+(prefix+", " if prefix else "")+f"""COUNT(*) AS payment_count,
      SUM(eur_amount) AS payment_volume_eur,
      SUM(CASE WHEN {fraud} THEN 1 ELSE 0 END) AS fraud_count,
      SUM(CASE WHEN {fraud} THEN eur_amount ELSE 0 END) AS fraud_volume_eur,
      100.0*SUM(CASE WHEN {fraud} THEN eur_amount ELSE 0 END)/NULLIF(SUM(eur_amount),0) AS fraud_rate_pct
      FROM payments"""
    if where: sql+=" WHERE "+" AND ".join(where)
    if group_expr: sql+=" GROUP BY "+", ".join(group_expr)
    sql+=f" ORDER BY {sort_by} "+("DESC" if descending else "ASC")
    if group_by: sql+=", "+", ".join(f'"{x}" ASC' for x in group_by)
    sql+=" LIMIT ?"; params.append(limit+1)
    rows=query_rows(db,sql,params)
    return {"group_by":list(group_by),"filters":filters or {},"year":year,
            "inclusive_day_range":[start_day,end_day],"sort_by":sort_by,"descending":descending,
            "display_limit":limit,"more_groups":len(rows)>limit,"rows":rows[:limit],
            "fraud_rate_definition":"100 × fraudulent euro volume / total euro volume; not a count ratio."}
