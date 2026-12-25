"""Historical Olist scan and bounded review-only investigation."""
from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path

from domains.olist.warehouse import OlistWarehouse, RULE


def analyze(data,start,end,*,max_investigations=5):
    if type(max_investigations) is not int or not 1<=max_investigations<=20:
        raise ValueError("Invalid investigation budget")
    data=Path(data)
    with OlistWarehouse(data/"observations.duckdb") as store:
        daily=store.scan(start,end)
        alerts=[r for r in daily if r["status"]=="flagged"]
        # Rank after historical scan only for a retrospective report; an
        # online monitor would act chronologically, not use future ranking.
        ranked=sorted(alerts,key=lambda r:(-r["excess_missed_vs_baseline"],r["due_day"]))[:max_investigations]
        investigations=[store.investigate(r["due_day"]) for r in ranked]
        summary=store.extract_summary()
    stats=dict(Counter(r["status"] for r in daily))
    eligible=sum(x["eligible"] for x in daily)
    missed=sum(x["missed"] for x in daily)
    return {"domain":"olist","mode":"historical_real_extract_or_local_fixture","rule":RULE,
            "period":{"start":start,"end":end},"extract_summary":summary,
            "scan_summary":{"days":len(daily),"statuses":stats,"eligible_orders":eligible,
                            "missed_due_orders":missed,"missed_due_rate":missed/eligible if eligible else None},
            "daily":daily,"investigations":investigations,
            "ground_truth_available":False}


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    modes=parser.add_subparsers(dest="mode",required=True)
    scan=modes.add_parser("scan"); scan.add_argument("--data",type=Path,required=True)
    scan.add_argument("--start",required=True);scan.add_argument("--end",required=True)
    scan.add_argument("--max-investigations",type=int,default=5)
    scan.add_argument("--output",type=Path,required=True)
    inspect=modes.add_parser("investigate");inspect.add_argument("--data",type=Path,required=True)
    inspect.add_argument("--day",required=True); inspect.add_argument("--as-of")
    args=parser.parse_args(argv)
    if args.mode=="scan":
        report=analyze(args.data,args.start,args.end,max_investigations=args.max_investigations)
        args.output.parent.mkdir(parents=True,exist_ok=True)
        args.output.write_text(json.dumps(report,indent=2)+"\n")
        print(json.dumps({k:v for k,v in report.items() if k not in ("daily","investigations")},indent=2))
    else:
        with OlistWarehouse(args.data/"observations.duckdb") as store:
            print(json.dumps(store.investigate(args.day,as_of=args.as_of),indent=2))

if __name__=="__main__": main()
