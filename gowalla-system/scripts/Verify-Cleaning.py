"""Full-file regression without a database: python scripts/Verify-Cleaning.py INPUT OUTPUT [EXPECTED_SHA256]."""
import json
import sys
import time
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from app.cleaning import clean_file

if __name__=='__main__':
    source,output=map(Path,sys.argv[1:3]);start=time.perf_counter()
    result=clean_file(source,output,progress=lambda n,k,r:print(f'processed={n} kept={k} removed={r}',flush=True) if n%500000==0 else None)
    result['elapsed_seconds']=round(time.perf_counter()-start,2)
    if len(sys.argv)>3:result['matches_expected_sha256']=result['cleaned_sha256']==sys.argv[3]
    (output/'verification.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps(result,ensure_ascii=False,indent=2))
    if result.get('matches_expected_sha256') is False:raise SystemExit(1)
