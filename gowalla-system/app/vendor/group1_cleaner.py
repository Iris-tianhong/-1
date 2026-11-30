# -*- coding: utf-8 -*-
"""成员 A 全流程：在 Spyder 打开本文件，修改下面路径，然后按 F5。
Python 3.9+；数据处理只用标准库。Word 报告需可选 python-docx。
无须命令行参数；没有一次性读取全部数据。保留原始文件。
"""
# %% 1. 用户配置（通常只需要改这里）
INPUT_FILE = r"D:\课程\测绘工程案例\数据\测试数据loc-gowalla_totalCheckins.txt"
OUTPUT_DIR = r"D:\课程\测绘工程案例\数据\成员A_清洗结果"
DROP_ZERO_ZERO = False       # False：保留 (0,0) 并标记；True：剔除
WRITE_CSV = True            # 同时输出 CSV，便于数据库导入
MAKE_WORD_REPORT = True     # 装有 python-docx 时自动输出 Word；否则仍有 HTML/MD
PROGRESS_EVERY = 500_000

# %% 2. 导入库及字段定义
import csv
import gzip
import hashlib
import html
import json
import math
import re
import sqlite3
import tempfile
import time
from collections import Counter
from contextlib import ExitStack, closing
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path

FIELDS = ['user_id', 'checkin_time_utc', 'latitude', 'longitude', 'location_id']
LABELS = {'field_count': '字段数量错误', 'missing_value': '关键字段缺失',
          'invalid_user_id': '用户标识无效', 'invalid_location_id': '地点标识无效',
          'invalid_time': '时间格式或日期无效', 'invalid_latitude': '纬度非有限数值',
          'invalid_longitude': '经度非有限数值', 'latitude_range': '纬度越界',
          'longitude_range': '经度越界', 'duplicate': '五字段重复',
          'zero_zero': '坐标为零零待核查'}
MISSING = {'', 'na', 'n/a', 'nan', 'null', 'none', 'nat'}
TIME_RE = re.compile(r'^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|[+-]\d{2}:\d{2})?$')
ID_RE = re.compile(r'^\d+$')


def read_lines(path):
    """逐行读取原始无表头 TSV，支持 .txt 与 .txt.gz；保留空字段。"""
    opener = gzip.open if path.suffix.lower() == '.gz' else open
    with opener(path, 'rt', encoding='utf-8-sig', newline='') as f:
        for line_no, raw in enumerate(f, 1):
            text = raw.rstrip('\r\n')
            yield line_no, text, text.split('\t')


def decimal_text(value):
    """数值等价归一化，保留输入十进制精度，不对坐标作粗精度四舍五入。"""
    if value == 0:
        return '0'
    text = format(value, 'f')
    return text.rstrip('0').rstrip('.') if '.' in text else text


def validate(values):
    """返回规范记录、所有已检出的硬错误、缺失字段列表。
    缺失值不做均值/零填充；时间缺少时区时按 UTC 解释。
    """
    issues, missing = [], []
    if len(values) != 5:
        issues.append('field_count')
    a = (values + [''] * 5)[:5]
    a = [v.strip() for v in a]
    missing = [FIELDS[i] for i, v in enumerate(a) if v.lower() in MISSING]
    if missing:
        issues.append('missing_value')
    normalized = list(a)
    for i, name in [(0, 'user_id'), (4, 'location_id')]:
        if FIELDS[i] in missing:
            continue
        if not ID_RE.fullmatch(a[i]) or len(a[i]) > 18:
            issues.append('invalid_' + name)
        else:
            normalized[i] = str(int(a[i]))
    if FIELDS[1] not in missing:
        try:
            if not TIME_RE.fullmatch(a[1]):
                raise ValueError('not ISO datetime')
            dt = datetime.fromisoformat(a[1].replace('Z', '+00:00'))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            dt = dt.astimezone(timezone.utc)
            # 固定六位微秒，保证不同输入表示的同一时刻被识别为相同。
            normalized[1] = dt.isoformat(timespec='microseconds').replace('+00:00', 'Z')
        except (ValueError, OverflowError):
            issues.append('invalid_time')
    for i, name, bound in [(2, 'latitude', 90), (3, 'longitude', 180)]:
        if FIELDS[i] in missing:
            continue
        try:
            # 限制输入长度，避免异常文本导致超大十进制展开。
            if len(a[i]) > 100:
                raise ValueError('coordinate too long')
            value = Decimal(a[i])
            if not value.is_finite():
                raise ValueError('coordinate not finite')
            if value < -bound or value > bound:
                issues.append(name + '_range')
            else:
                normalized[i] = decimal_text(value)
        except (ValueError, InvalidOperation):
            issues.append('invalid_' + name)
    return normalized, issues, missing


def make_profile():
    return {'rows': 0, 'missing': Counter(), 'latitude_min': None, 'latitude_max': None,
            'longitude_min': None, 'longitude_max': None, 'time_min': None, 'time_max': None,
            'zero_zero': 0}


def update_profile(profile, values, missing):
    profile['rows'] += 1
    profile['missing'].update(missing)
    for i, name in [(2, 'latitude'), (3, 'longitude')]:
        if i >= len(values):
            continue
        try:
            v = float(values[i])
            if not math.isfinite(v):
                continue
            lo, hi = name + '_min', name + '_max'
            profile[lo] = v if profile[lo] is None else min(v, profile[lo])
            profile[hi] = v if profile[hi] is None else max(v, profile[hi])
        except ValueError:
            pass


def sha256(path):
    result = hashlib.sha256()
    with path.open('rb') as f:
        for block in iter(lambda: f.read(1024 * 1024), b''):
            result.update(block)
    return result.hexdigest()


def write_csv(path, rows):
    with path.open('w', encoding='utf-8-sig', newline='') as f:
        csv.writer(f).writerows(rows)


# %% 3. 运行读取、校验、去重和输出

def run(input_file, output_dir, drop_zero_zero=False, write_clean_csv=True, make_word=True):
    start = time.perf_counter()
    source, out = Path(input_file).expanduser(), Path(output_dir).expanduser()
    if not source.is_file() and source.with_suffix(source.suffix + '.gz').is_file():
        source = source.with_suffix(source.suffix + '.gz')
        print('自动匹配压缩文件：', source)
    if not source.is_file():
        raise FileNotFoundError('找不到数据，请修改文件顶部 INPUT_FILE：' + str(source))
    out.mkdir(parents=True, exist_ok=True)
    clean_txt = out / 'cleaned_checkins.txt'
    clean_csv = out / 'cleaned_checkins.csv'
    anomaly_csv = out / 'anomalies.csv'
    if source.resolve() in {clean_txt.resolve(), clean_csv.resolve(), anomaly_csv.resolve()}:
        raise ValueError('输入文件不能是即将写出的清洗结果。请选择原始文件。')
    raw, cleaned = make_profile(), make_profile()
    all_issues, removal_reasons, widths, months = Counter(), Counter(), Counter(), Counter()
    preview, first_rows = [], []
    invalid_rows = duplicate_rows = zero_removed = 0
    print('开始处理：', source)
    print('输出目录：', out)
    with tempfile.TemporaryDirectory(prefix='dedup_', dir=out) as tmp:
        with closing(sqlite3.connect(str(Path(tmp) / 'keys.sqlite'))) as db:
            db.execute('PRAGMA journal_mode=OFF')
            db.execute('PRAGMA synchronous=OFF')
            db.execute('PRAGMA cache_size=-65536')
            db.execute('CREATE TABLE seen (k TEXT PRIMARY KEY, first_line INTEGER, uid INTEGER, lid INTEGER) WITHOUT ROWID')
            db.execute('BEGIN')
            with ExitStack() as stack:
                tf = stack.enter_context(clean_txt.with_suffix('.txt.partial').open('w', encoding='utf-8', newline=''))
                tw = csv.writer(tf, delimiter='\t', lineterminator='\n')
                tw.writerow(FIELDS)
                cw = None
                if write_clean_csv:
                    cf = stack.enter_context(clean_csv.with_suffix('.csv.partial').open('w', encoding='utf-8-sig', newline=''))
                    cw = csv.writer(cf, lineterminator='\n')
                    cw.writerow(FIELDS)
                af = stack.enter_context(anomaly_csv.with_suffix('.csv.partial').open('w', encoding='utf-8-sig', newline=''))
                aw = csv.writer(af)
                aw.writerow(['source_line', 'action', 'issue_codes', 'issue_explanation', 'first_duplicate_line', 'raw_line'])
                for line_no, text, values in read_lines(source):
                    widths[len(values)] += 1
                    if len(first_rows) < 5:
                        first_rows.append({'line': line_no, 'values': values})
                    record, problems, missing = validate(values)
                    update_profile(raw, values, missing)
                    zero = (not any(x in problems for x in ['invalid_latitude', 'invalid_longitude', 'latitude_range', 'longitude_range'])
                            and not any(x in missing for x in ['latitude', 'longitude'])
                            and record[2] == '0' and record[3] == '0')
                    raw['zero_zero'] += int(zero)
                    if 'invalid_time' not in problems and FIELDS[1] not in missing:
                        stamp = record[1]
                        raw['time_min'] = min(raw['time_min'], stamp) if raw['time_min'] else stamp
                        raw['time_max'] = max(raw['time_max'], stamp) if raw['time_max'] else stamp
                    all_issues.update(problems)
                    action, first = 'kept_review', ''
                    if problems:
                        invalid_rows += 1
                        removal_reasons[problems[0]] += 1
                        action = 'removed_invalid'
                    elif zero and drop_zero_zero:
                        zero_removed += 1
                        removal_reasons['zero_zero'] += 1
                        action = 'removed_zero_zero'
                        problems.append('zero_zero')
                    else:
                        key = '\x00'.join(record)
                        try:
                            db.execute('INSERT INTO seen VALUES (?, ?, ?, ?)', (key, line_no, int(record[0]), int(record[4])))
                        except sqlite3.IntegrityError:
                            duplicate_rows += 1
                            removal_reasons['duplicate'] += 1
                            all_issues['duplicate'] += 1
                            first = db.execute('SELECT first_line FROM seen WHERE k=?', (key,)).fetchone()[0]
                            problems.append('duplicate')
                            action = 'removed_duplicate'
                        else:
                            tw.writerow(record)
                            if cw:
                                cw.writerow(record)
                            update_profile(cleaned, record, [])
                            cleaned['zero_zero'] += int(zero)
                            stamp = record[1]
                            cleaned['time_min'] = min(cleaned['time_min'], stamp) if cleaned['time_min'] else stamp
                            cleaned['time_max'] = max(cleaned['time_max'], stamp) if cleaned['time_max'] else stamp
                            months[stamp[:7]] += 1
                            if len(preview) < 20:
                                preview.append(dict(zip(FIELDS, record)))
                    if zero and 'zero_zero' not in problems:
                        problems.append('zero_zero')
                    if problems:
                        aw.writerow([line_no, action, ';'.join(problems), '；'.join(LABELS[x] for x in problems), first, text])
                    # 进度与提交在所有分支后执行，异常行也会推进进度。
                    if line_no % 100_000 == 0:
                        db.commit()
                        db.execute('BEGIN')
                    if line_no % PROGRESS_EVERY == 0:
                        print(f'已读取 {line_no:,} 行，保留 {cleaned["rows"]:,} 行，耗时 {time.perf_counter()-start:.1f} 秒', flush=True)
            db.commit()
            users = db.execute('SELECT COUNT(DISTINCT uid) FROM seen').fetchone()[0]
            locations = db.execute('SELECT COUNT(DISTINCT lid) FROM seen').fetchone()[0]
    clean_txt.with_suffix('.txt.partial').replace(clean_txt)
    if write_clean_csv:
        clean_csv.with_suffix('.csv.partial').replace(clean_csv)
    anomaly_csv.with_suffix('.csv.partial').replace(anomaly_csv)
    removed = invalid_rows + duplicate_rows + zero_removed
    assert raw['rows'] == cleaned['rows'] + removed, '行数核对未通过'
    summary = {'version': '2.0-spyder', 'source': str(source.resolve()),
               'source_sha256': sha256(source), 'columns': FIELDS, 'column_count_distribution': dict(widths),
               'raw': raw, 'cleaned': cleaned, 'invalid_rows': invalid_rows,
               'duplicate_rows': duplicate_rows, 'zero_zero_removed': zero_removed,
               'removed_rows': removed, 'issue_counts_overlapping': dict(all_issues),
               'removal_primary_reason': dict(removal_reasons), 'clean_unique_users': users,
               'clean_unique_locations': locations, 'monthly_clean_counts': dict(sorted(months.items())),
               'drop_zero_zero': drop_zero_zero, 'row_balance_verified': True,
               'raw_preview': first_rows, 'clean_preview': preview,
               'elapsed_seconds': round(time.perf_counter() - start, 2)}
    table = [['指标', '原始数据', '清洗后数据', '说明'],
             ['记录数', raw['rows'], cleaned['rows'], '不含输出表头'],
             ['剔除记录数', '', removed, '硬错误、去重和可选零坐标剔除之和'],
             ['纬度最小值', raw['latitude_min'], cleaned['latitude_min'], '原始范围包含越界数值'],
             ['纬度最大值', raw['latitude_max'], cleaned['latitude_max'], ''],
             ['经度最小值', raw['longitude_min'], cleaned['longitude_min'], ''],
             ['经度最大值', raw['longitude_max'], cleaned['longitude_max'], ''],
             ['最早有效时间 UTC', raw['time_min'], cleaned['time_min'], '规范化后统计'],
             ['最晚有效时间 UTC', raw['time_max'], cleaned['time_max'], ''],
             ['坐标 (0,0)', raw['zero_zero'], cleaned['zero_zero'], '默认保留待核查'],
             ['唯一用户数', '', users, '清洗后精确统计'],
             ['唯一地点数', '', locations, '清洗后精确统计']]
    for field in FIELDS:
        table.append([field + ' 缺失数', raw['missing'][field], cleaned['missing'][field], '缺列也视为相应字段缺失'])
    write_csv(out / 'before_after.csv', table)
    write_csv(out / 'issue_statistics.csv', [['问题代码', '中文说明', '检测数', '作为首要剔除原因的数量']] +
              [[k, v, raw['zero_zero'] if k == 'zero_zero' else all_issues[k], removal_reasons[k]] for k, v in LABELS.items()])
    write_csv(out / 'field_dictionary.csv', [['字段', '含义', '输出类型', '检查规则'],
        ['user_id', '用户标识', '整数', '0 到 18 位非负整数'],
        ['checkin_time_utc', 'UTC 签到时刻', 'ISO 8601 字符串', '合法日期时间，统一六位微秒和 Z'],
        ['latitude', '纬度', '十进制数', '-90 到 90，有限数'],
        ['longitude', '经度', '十进制数', '-180 到 180，有限数'],
        ['location_id', '地点标识', '整数', '0 到 18 位非负整数']])
    (out / 'cleaning_summary.json').write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding='utf-8')
    sections = report_sections(summary)
    write_reports(out, summary, sections, table, make_word)
    print(f'完成：原始 {raw["rows"]:,}，保留 {cleaned["rows"]:,}，剔除 {removed:,}；行数核对通过。')
    print('结果位于：', out.resolve())
    return summary, preview


# %% 4. 数据清洗技术报告（由本轮统计自动填写）

def report_sections(s):
    r, c = s['raw'], s['cleaned']
    return [
        ('1 任务目标与实施范围',
         '本部分承担成员 A 数据预处理任务，建立从原始签到文件到标准清洗数据的可重复处理流程。'
         '工作包括读取与结构检查、原始统计、缺失值处理、重复识别、坐标校验、时间转换、清洗输出、异常追溯和统计报告。'
         '清洗后的数据交给组内数据库与服务系统开发成员继续使用。课程要求整个小组至少在两个节点上测试分布式存储；'
         '本程序中的 SQLite 只用于磁盘去重，不代表已经完成两节点数据库部署。'),
        ('2 原始数据结构与核查',
         f'实际逐行读取 {r["rows"]:,} 条记录。课程 PDF 标注 6,442,890 条，应以实际文件统计值作为本次清洗的分母。'
         '输入没有表头，以制表符分隔；五个字段依次为用户编号、签到时间、纬度、经度和地点编号。'
         '文件支持普通文本及 gzip 压缩版本。时间原值一般使用末尾 Z 表示 UTC。'
         f'本轮列数分布为 {s["column_count_distribution"]}，各字段缺失情况见对比表。'),
        ('3 读取与缺失值处理',
         '程序按行读取文件，仅保留当前行、少量预览和累计统计。缺失标记包括空字符串、NA、N/A、NaN、NULL、None 和 NaT，大小写不敏感。'
         '字段不足时，对缺失位置补充缺失统计，同时记录列数异常。用户、时间、位置和地点是签到的核心信息，缺失时不使用均值或零值填补，'
         '而是将整条记录移入异常表，保留原始行号与原文。这样可避免填补过程人为制造位置或时间。'),
        ('4 标识字段与时间规范化',
         '用户编号和地点编号要求为最多 18 位的非负整数，编号 0 有效。时间要求包含完整年月日和时分秒，支持 Z、明确时区偏移及最多六位小数秒，'
         '先检查结构，再利用日期库判断真实日历有效性。带时区的记录统一换算成 UTC；无时区的记录按 UTC 解释，该假设需在使用其他来源时重新确认。'
         '最终格式为 YYYY-MM-DDTHH:MM:SS.ffffffZ。2020-01-01T00:00:00Z 与同一时刻的其他时区表示将获得一致的去重键。'),
        ('5 经纬度检查与疑似记录',
         '纬度采用闭区间 [-90,90]，经度采用闭区间 [-180,180]，并排除非数值、无穷大等内容。'
         '使用十进制数规范化坐标，仅去除无意义尾零，不按小数位粗略取整，避免把相邻签到点合并。'
         f'原始数据中发现 (0,0) 坐标 {r["zero_zero"]} 条，清洗后剩余 {c["zero_zero"]} 条。'
         f'本轮 DROP_ZERO_ZERO={s["drop_zero_zero"]}。零零坐标在数值范围上合法，默认记录为疑似并保留，组内有明确规则时可切换为剔除。'
         '范围合法只说明通过基础校验，不能证明真实位置、定位精度或坐标参考系统。'),
        ('6 重复识别与异常追溯',
         '重复键采用经过规范化的五字段组合，保留最先出现的一条，后续相同记录删除；不只按用户或地点编号删除。'
         'SQLite 主键存储在临时磁盘库中，避免为全部签到键占用大量内存；异常表可追溯到首条重复记录行号。'
         '一条原始记录只在异常表出现一次，可以同时带多个问题代码。问题检测数量允许重叠；首要剔除原因与总剔除数互斥核算，避免重复计数。'),
        ('7 全量清洗结果与验证',
         f'本轮原始 {r["rows"]:,} 条，保留 {c["rows"]:,} 条，剔除 {s["removed_rows"]:,} 条。'
         f'其中硬错误记录 {s["invalid_rows"]} 条，重复记录 {s["duplicate_rows"]} 条，按配置剔除零零坐标 {s["zero_zero_removed"]} 条。'
         f'清洗后唯一用户 {s["clean_unique_users"]:,} 个、唯一地点 {s["clean_unique_locations"]:,} 个。'
         f'核算关系为 {r["rows"]:,} = {c["rows"]:,} + {s["removed_rows"]:,}。'
         f'核心清洗和统计耗时约 {s["elapsed_seconds"]:.1f} 秒，实际运行时间取决于本机磁盘和处理器。'
         '输出再次独立逐行校验，检查行数、格式、坐标合法性、重复键和异常数量，以 verification.json 记录实际验证结果。'),
        ('8 文件交接与复现方法',
         '在 Spyder 中打开主程序，修改顶部 INPUT_FILE 和 OUTPUT_DIR，按 F5 运行。若指定 txt 不存在而同名 txt.gz 存在，程序自动匹配压缩文件。'
         '默认输出清洗 TXT 和 CSV、异常 CSV、字段字典、前后对比、问题统计、JSON 摘要、HTML 与 Markdown 报告；可选 Word 报告。'
         '清洗 TXT 是 UTF-8 TSV，CSV 为 UTF-8 BOM，均有一行表头；数据库导入时应跳过或识别表头。时间以 UTC 存储，展示本地时间应在服务端显式转换。'
         '数据库字段建议 BIGINT、支持微秒的 UTC 时间类型和双精度或适当精度的十进制坐标。'
         '程序返回 SUMMARY 和 CLEAN_PREVIEW，便于在 Spyder 变量查看器查看统计与前 20 条记录。'),
        ('9 限制与总结',
         '本次完成成员 A 的数据读取与清洗交付，得到格式统一、可追溯的数据。基础清洗没有擅自更改疑似坐标，也没有限定为某一城市。'
         '签到时间与位置之间不能直接等同于完整出行轨迹；异常速度、同一地点坐标一致性、精确坐标参考系统和签到真实性需额外依据。'
         '不同组员如更改零零坐标策略或去重字段，须同步修改报告与导入记录数。本文为成员 A 的技术报告部分，最终小组报告仍需整合分布式存储、服务系统与测试内容。')]


def write_reports(out, s, sections, table, make_word):
    title = 'Gowalla签到数据读取与清洗技术报告'
    text = '# ' + title + '\n\n成员 A 数据预处理\n\n'
    for name, body in sections:
        text += '## ' + name + '\n\n' + body + '\n\n'
    text += '## 清洗前后对比表\n\n' + '\n'.join('| ' + ' | '.join(map(str, row)) + ' |' for row in [table[0], ['---']*4] + table[1:])
    (out/'technical_report.md').write_text(text, encoding='utf-8')
    blocks = ''.join('<h2>'+html.escape(n)+'</h2><p>'+html.escape(b)+'</p>' for n,b in sections)
    cells = ''.join('<tr>'+''.join('<td>'+html.escape(str(c))+'</td>' for c in row)+'</tr>' for row in table)
    page = '<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>'+title+'</title><style>body{max-width:900px;margin:45px auto;font:16px/1.8 "Microsoft YaHei",sans-serif;color:#222;padding:0 24px}h1{text-align:center}h2{font-size:20px;margin-top:30px}table{border-collapse:collapse;width:100%;font-size:14px}td{border-bottom:1px solid #ccc;padding:8px}tr:first-child{font-weight:bold}p{text-indent:2em}@media print{body{margin:0}h2{break-after:avoid}tr{break-inside:avoid}}</style><h1>'+title+'</h1><p>成员 A 数据预处理</p>'+blocks+'<h2>清洗前后对比表</h2><table>'+cells+'</table></html>'
    (out/'technical_report.html').write_text(page, encoding='utf-8')
    if make_word:
        try:
            from docx import Document
            from docx.shared import Pt, Cm, RGBColor
            from docx.oxml import OxmlElement
            from docx.oxml.ns import qn
        except ImportError:
            print('未安装 python-docx，已生成 HTML/MD 报告。需要 Word 可在 IPython 控制台运行 %pip install python-docx 后重跑。')
            return
        doc = Document()
        sec = doc.sections[0]
        sec.top_margin = sec.bottom_margin = Cm(2.3)
        sec.left_margin = sec.right_margin = Cm(2.5)
        for style in ['Normal','Title','Heading 1']:
            st = doc.styles[style]
            st.font.name = 'Times New Roman'
            st.font.color.rgb = RGBColor(0, 0, 0)
            st._element.get_or_add_rPr().rFonts.set(qn('w:eastAsia'), '宋体' if style=='Normal' else '黑体')
            st.font.size = Pt(10.5 if style=='Normal' else 12)
        normal = doc.styles['Normal'].paragraph_format
        normal.line_spacing = Pt(16)
        normal.first_line_indent = Pt(21)
        normal.space_after = Pt(3)
        doc.add_paragraph(title, 'Title').alignment = 1
        doc.add_paragraph('成员 A 数据预处理').alignment = 1
        for name, body in sections:
            doc.add_heading(name, 1)
            doc.add_paragraph(body)
        doc.add_page_break()
        doc.add_heading('清洗前后对比表', 1)
        tbl = doc.add_table(rows=1, cols=3)
        headers = ['指标','原始数据','清洗后数据']
        for cell, txt in zip(tbl.rows[0].cells,headers): cell.text=txt
        for row in table[1:]:
            for cell, value in zip(tbl.add_row().cells,row[:3]): cell.text=str(value)
        for i,row in enumerate(tbl.rows):
            for cell in row.cells:
                for p in cell.paragraphs:
                    p.paragraph_format.first_line_indent=Pt(0)
                    for run in p.runs: run.font.size=Pt(9)
                borders = OxmlElement('w:tcBorders')
                for side in ['top','bottom']:
                    b=OxmlElement('w:'+side)
                    b.set(qn('w:val'),'single' if (i==0 or (i==len(tbl.rows)-1 and side=='bottom')) else 'nil')
                    b.set(qn('w:sz'),'8')
                    borders.append(b)
                cell._tc.get_or_add_tcPr().append(borders)
        # 清除模板自带的标题装饰线。
        for element in [doc._element, doc.styles.element]:
            for border in list(element.iter(qn('w:pBdr'))):
                border.getparent().remove(border)
        header_repeat = OxmlElement('w:tblHeader')
        tbl.rows[0]._tr.get_or_add_trPr().append(header_repeat)
        doc.save(out/'成员A_数据清洗技术报告.docx')


# %% 5. Spyder 入口：按 F5 执行，结果出现在变量查看器
if __name__ == '__main__':
    SUMMARY, CLEAN_PREVIEW = run(INPUT_FILE, OUTPUT_DIR, DROP_ZERO_ZERO, WRITE_CSV, MAKE_WORD_REPORT)
