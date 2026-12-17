"""Run final cross-artifact coherence audit on an output directory."""
import argparse, json, os
from final_artifact_audit import audit_and_write

def main():
    ap=argparse.ArgumentParser()
    ap.add_argument("directory")
    ap.add_argument("--output", default="FIS_FINAL_ARTIFACT_COHERENCE_AUDIT.json")
    a=ap.parse_args()
    out=os.path.join(a.directory,a.output)
    report=audit_and_write(a.directory,out)
    print("FIS FINAL ARTIFACT AUDIT")
    print(json.dumps(report["counts"],ensure_ascii=False))
    print("decision:",report["release_decision"])
    print("report:",out)
    return 0 if report["release_decision"] == "ARTIFACT_COHERENCE_PASS" else 2
if __name__ == "__main__": raise SystemExit(main())
