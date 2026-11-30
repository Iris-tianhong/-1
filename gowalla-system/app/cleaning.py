import csv
import hashlib
import sqlite3
import tempfile
from contextlib import closing
from decimal import Decimal,InvalidOperation
from pathlib import Path
from .vendor.group1_cleaner import FIELDS,validate

RULE_VERSION='group1-v2-adapter1'
def normalize(values):
    values=[str(x) for x in values]
    if any(len(x)>100 for x in values):raise ValueError('字段过长')
    if len(values)==5:
        for value in values[2:4]:
            try:
                number=Decimal(value)
                if number.is_finite() and abs(number.as_tuple().exponent)>100:raise ValueError('坐标指数超出支持范围')
            except InvalidOperation:pass
    record,errors,_=validate(values)
    if errors:raise ValueError(','.join(errors))
    # Bound decimal expansion before database insertion, preserving all Gowalla precision.
    if any(len(record[i])>120 for i in [2,3]):raise ValueError('坐标精度超出支持范围')
    return record

def clean_file(source:Path,output:Path,drop_zero=False,progress=None,cancel=None):
    """Reuse Group 1 exact validation and SQLite dedup strategy; adapter adds headers and tasks."""
    output.mkdir(parents=True,exist_ok=False)
    raw=kept=removed=duplicates=review=0
    with tempfile.TemporaryDirectory(prefix='gowalla-dedup-') as temporary, \
         closing(sqlite3.connect(Path(temporary)/'dedup.sqlite')) as db, source.open(encoding='utf-8-sig',newline='') as src, \
         (output/'cleaned.tsv.partial').open('w',encoding='utf-8',newline='') as dst, \
         (output/'anomalies.csv').open('w',encoding='utf-8-sig',newline='') as bad:
        db.execute('CREATE TABLE seen(k TEXT PRIMARY KEY) WITHOUT ROWID')
        db.execute('PRAGMA journal_mode=OFF')
        db.execute('PRAGMA synchronous=OFF')
        db.execute('PRAGMA cache_size=-65536')
        writer=csv.writer(dst,delimiter='\t',lineterminator='\n');writer.writerow(FIELDS)
        issues=csv.writer(bad);issues.writerow(['source_line','action','reason','raw'])
        for line_no,line in enumerate(src,1):
            values=line.rstrip('\r\n').split('\t')
            if line_no==1 and values==FIELDS:continue
            raw+=1
            try:
                record=normalize(values)
                zero=record[2]=='0' and record[3]=='0'
                if zero and drop_zero:raise ValueError('zero_zero')
                try:db.execute('INSERT INTO seen VALUES (?)',('\0'.join(record),))
                except sqlite3.IntegrityError:
                    duplicates+=1;raise ValueError('duplicate')
                writer.writerow(record);kept+=1
                if zero:review+=1;issues.writerow([line_no,'kept_review','zero_zero',line.rstrip()])
            except ValueError as error:
                removed+=1;issues.writerow([line_no,'removed',str(error),line.rstrip()])
            if raw%10000==0:
                db.commit()
                if progress:progress(raw,kept,removed)
                if cancel and cancel():raise InterruptedError('任务已取消')
        db.commit()
    if cancel and cancel():raise InterruptedError('任务已取消')
    (output/'cleaned.tsv.partial').replace(output/'cleaned.tsv')
    return {'raw_rows':raw,'clean_rows':kept,'removed_rows':removed,'file_duplicates':duplicates,
            'zero_zero_kept':review,'rule_version':RULE_VERSION,'cleaned_sha256':file_hash(output/'cleaned.tsv')}

def file_hash(path):
    d=hashlib.sha256()
    with Path(path).open('rb') as f:
        for block in iter(lambda:f.read(1024*1024),b''):d.update(block)
    return d.hexdigest()
