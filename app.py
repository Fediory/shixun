"""Coffee staffing demo. Python 3.7+, standard library only."""
import argparse
import copy
import json
import re
import sys
from datetime import datetime, timedelta
from pathlib import Path

from workflow.message_parse import draft_invitation, parse_leave_message

STATE = Path(__file__).parent / 'data' / 'state.json'


def seed():
    names = ['小李', '小王', '小陈', '小赵', '小周', '小吴', '小郑', '小林']
    employees = []
    for i, name in enumerate(names):
        employees.append(dict(id='E%d' % (i + 1), name=name,
                              role='senior' if i < 4 else 'part_time',
                              certified=i < 4, rate=[40, 30, 35, 28, 20, 22, 24, 25][i],
                              other_hours=[32, 32, 32, 39, 24, 24, 20, 20][i],
                              available=[7, 18]))
    shifts = [dict(id='S%d' % (i + 1), employee=e, date='2026-11-29', start=7, end=11,
                   role=role) for i, (e, role) in enumerate([
                       ('E1', 'senior'), ('E5', 'part_time'), ('E6', 'part_time')])]
    return dict(employees=employees, shifts=shifts, original_shifts=copy.deepcopy(shifts),
                leaves=[], events=[], logs=[], version=0,
                rules=dict(weekly_limit=40, peak_date='2026-11-29', start=7, end=11,
                           required=dict(senior=1, part_time=2)))


def employee(s, eid):
    return next(e for e in s['employees'] if e['id'] == eid)


def hours(s, eid):
    return employee(s, eid)['other_hours'] + sum(x['end']-x['start'] for x in s['shifts'] if x['employee'] == eid)


def overlap(a, b):
    return a['date'] == b['date'] and a['start'] < b['end'] and b['start'] < a['end']


def reasons(s, e, gap):
    out = []
    if e['role'] != gap['role'] or (gap['role'] == 'senior' and not e['certified']):
        out.append('岗位或持证资深资格不符')
    if not (e['available'][0] <= gap['start'] and gap['end'] <= e['available'][1]):
        out.append('不在可工作时段')
    if any(x['employee'] == e['id'] and overlap(x, gap) for x in s['shifts']):
        out.append('与现有班次重叠')
    if any(x['employee'] == e['id'] and overlap(x, gap) for x in s['leaves']):
        out.append('该时段已请假')
    projected = hours(s, e['id']) + gap['end']-gap['start']
    if projected > s['rules']['weekly_limit']:
        out.append('周工时 %.1f > 上限 %s' % (projected, s['rules']['weekly_limit']))
    return out


def coverage(s):
    r = s['rules']
    gaps = []
    for t in range(r['start'], r['end']):
        for role, required in r['required'].items():
            count = sum(1 for x in s['shifts'] if x['date'] == r['peak_date'] and x['role'] == role
                        and x['start'] <= t and x['end'] >= t + 1)
            if count < required:
                gaps.append(dict(date=r['peak_date'], start=t, end=t+1, role=role, missing=required-count))
    return gaps


def cost(s, shifts):
    return sum(employee(s, x['employee'])['rate'] * (x['end']-x['start']) for x in shifts)


def log(s, message):
    s['logs'].append(dict(time=datetime.now().isoformat(timespec='seconds'), message=message))


def offer(s, ev):
    ranked, excluded = [], []
    for e in s['employees']:
        why = reasons(s, e, ev['gap'])
        if e['id'] in ev['tried']:
            why.append('本事件已联系，不再重复邀请')
        if why:
            excluded.append(dict(employee=e['id'], reasons=why))
        else:
            ranked.append(dict(employee=e['id'], cost=e['rate'] * (ev['gap']['end']-ev['gap']['start']),
                               weekly_hours=hours(s, e['id'])))
    ranked.sort(key=lambda x: (x['cost'], x['weekly_hours'], x['employee']))
    ev['ranking'] = ranked
    ev['excluded'] = excluded
    ev['candidate'] = ranked[0]['employee'] if ranked else None
    ev['status'] = '协商中' if ranked else '待店长审批'
    if not ranked:
        ev['proposal'] = '申请跨店借调；借入人员资格、工时和可用性确认前，岗位缺口仍未解决。也可由店长另行评估缩减服务或暂停营业。'
    log(s, '%s：%s，候选 %s' % (ev['id'], ev['status'], ev['candidate']))


def leave(s, eid, date, start, end):
    employee(s, eid)
    if date != s['rules']['peak_date']:
        raise ValueError('基础演示仅支持 2026-11-29；其他日期请扩展数据集')
    if not 0 <= start < end <= 24:
        raise ValueError('时间必须为 0—24 的整数小时，且开始早于结束')
    request = dict(employee=eid, date=date, start=start, end=end)
    if any(x == request for x in s['leaves']):
        raise ValueError('请假事件已存在，不能重复提交')
    s['leaves'].append(request)
    affected = [x for x in s['shifts'] if x['employee'] == eid and overlap(x, request)]
    for x in affected:
        s['shifts'].remove(x)
        a, b = max(start, x['start']), min(end, x['end'])
        for left, right, suffix in [(x['start'], a, 'L'), (b, x['end'], 'R')]:
            if left < right:
                part = dict(x, id=x['id']+suffix, start=left, end=right)
                s['shifts'].append(part)
        ev = dict(id='EV%d' % (len(s['events'])+1), gap=dict(date=date, start=a, end=b, role=x['role']),
                  absent=eid, tried=[], replies=[], before_cost=cost(s, s['shifts']),
                  removed_cost=(b-a)*employee(s, eid)['rate'], before_hours={e['id']: hours(s, e['id']) for e in s['employees']})
        s['events'].append(ev)
        offer(s, ev)
    log(s, '%s 请假 %s %s—%s，受影响班次数 %s' % (eid, date, start, end, len(affected)))
    # Refresh outstanding invitations against the new schedule/leave data.
    for ev in s['events']:
        if ev['status'] == '协商中' and reasons(s, employee(s, ev['candidate']), ev['gap']):
            offer(s, ev)


def reply(s, event_id, eid, answer, reason=''):
    ev = next(x for x in s['events'] if x['id'] == event_id)
    if ev['status'] != '协商中' or ev['candidate'] != eid:
        raise ValueError('邀请已失效、已处理或回复员工不是当前候选')
    ev['replies'].append(dict(employee=eid, answer=answer, reason=reason))
    ev['tried'].append(eid)
    why = reasons(s, employee(s, eid), ev['gap'])
    if answer == 'no' or why:
        log(s, '%s：%s 拒绝或校验失败：%s' % (event_id, eid, reason or '；'.join(why)))
        offer(s, ev)
        return
    shift = dict(ev['gap'], id='replacement-'+event_id, employee=eid)
    s['shifts'].append(shift)
    ev['status'] = '已完成'
    ev['replacement'] = eid
    ev['replacement_cost'] = employee(s, eid)['rate']*(shift['end']-shift['start'])
    ev['after_hours'] = {e['id']: hours(s, e['id']) for e in s['employees']}
    log(s, '%s：%s 同意，重新校验通过，排班已更新' % (event_id, eid))


def parse_message(s, text, now):
    matches = [e['id'] for e in s['employees'] if e['name'] in text]
    date = re.search(r'\d{4}-\d{2}-\d{2}', text)
    time_text = re.sub(r'\d{4}-\d{2}-\d{2}', '', text)
    time = re.search(r'(\d{1,2})\s*点?\s*(?:到|至|—|-)\s*(\d{1,2})\s*点?', time_text)
    if len(matches) != 1 or not time or (not date and '明天' not in text):
        raise ValueError('请补充唯一员工姓名、日期和小时范围，例如：小李 2026-11-29 7到11点请假')
    day = date.group() if date else (datetime.strptime(now, '%Y-%m-%d')+timedelta(days=1)).strftime('%Y-%m-%d')
    return matches[0], day, int(time.group(1)), int(time.group(2))


def apply_message(s, text, today, client=None):
    """Parse a leave message with DeepSeek, then let the rule engine validate it."""
    parsed = parse_leave_message(text, {
        'today': today,
        'employees': [{'id': e['id'], 'name': e['name']} for e in s['employees']],
    }, client=client)
    if parsed['code'] != 'OK':
        raise ValueError(' '.join([parsed['message']] + parsed['questions']))
    if parsed.get('warning'):
        print(parsed['warning'], file=sys.stderr)
    fields = parsed['fields']
    before = {ev['id'] for ev in s['events']}
    leave(s, fields['employee_id'], fields['date'], fields['start_hour'], fields['end_hour'])
    log(s, '消息解析来源：%s' % ('DeepSeek' if parsed['source'] == 'model' else '有限格式规则'))
    if fields.get('reason'):
        log(s, '请假原因：%s' % fields['reason'])
    for ev in s['events']:
        if ev['id'] not in before:
            ev['source_message'] = text
            ev['parse_source'] = parsed['source']
            if fields.get('reason'):
                ev['reason'] = fields['reason']
            if ev.get('candidate'):
                role = '持证资深咖啡师' if ev['gap']['role'] == 'senior' else '兼职'
                ev['invitation_text'] = draft_invitation({
                    'absent_name': employee(s, ev['absent'])['name'],
                    'candidate_name': employee(s, ev['candidate'])['name'],
                    'date': ev['gap']['date'], 'start_hour': ev['gap']['start'],
                    'end_hour': ev['gap']['end'], 'role': role,
                    'reason': fields.get('reason') or '',
                }, client=client)
    return parsed


def show(s):
    print('\n=== 咖啡店动态排班（模拟规则，金额单位：元）===')
    print('高峰：2026-11-29 7—11；最低配置：1 名持证资深 + 2 名兼职；周工时上限 40')
    print('原计划成本：%s；当前排班成本：%s；变化：%+d' % (cost(s, s['original_shifts']), cost(s, s['shifts']), cost(s, s['shifts'])-cost(s, s['original_shifts'])))
    for e in s['employees']:
        print('%s %s %s 时薪 %s 周总工时 %s' % (e['id'], e['name'], e['role'], e['rate'], hours(s, e['id'])))
    print('\n当前班次：')
    for x in s['shifts']:
        print('%s %s %s %s—%s %s' % (x['id'], employee(s, x['employee'])['name'], x['date'], x['start'], x['end'], x['role']))
    print('\n未解决的逐小时缺口：', json.dumps(coverage(s), ensure_ascii=False))
    for ev in s['events']:
        print('\n%s %s：%s；当前候选：%s' % (ev['id'], ev['status'], ev['gap'], ev['candidate']))
        if ev.get('reason'):
            print('请假原因：', ev['reason'])
        if ev.get('parse_source'):
            print('解析来源：', 'DeepSeek' if ev['parse_source'] == 'model' else '有限格式规则')
        if ev.get('invitation_text'):
            print('邀请文案：', ev['invitation_text'])
        print('排序依据：补班成本 → 周总工时 → 员工 ID')
        print('候选：', ev['ranking'])
        for x in ev['excluded']:
            print('排除 %s：%s' % (x['employee'], '；'.join(x['reasons'])))
        if ev['status'] == '已完成':
            print('变更单：%s → %s，补位成本 %s，相对被替换班段成本变化 %+d' % (ev['absent'], ev['replacement'], ev['replacement_cost'], ev['replacement_cost']-ev['removed_cost']))
            print('补位前工时：%s；补位后工时：%s' % (ev['before_hours'], ev['after_hours']))
        if 'proposal' in ev:
            print('应急方案：', ev['proposal'])
    print('\n日志：')
    for row in s['logs']:
        print(row['time'], row['message'])


def save(s):
    STATE.parent.mkdir(exist_ok=True)
    s['version'] += 1
    temp = STATE.with_suffix('.tmp')
    temp.write_text(json.dumps(s, ensure_ascii=False, indent=2), encoding='utf-8')
    temp.replace(STATE)


def main():
    p = argparse.ArgumentParser(description='连锁咖啡店突发请假与动态排班基础演示')
    sub = p.add_subparsers(dest='command')
    sub.add_parser('reset', help='恢复初始模拟数据')
    sub.add_parser('show', help='查看排班、成本、候选与日志')
    a = sub.add_parser('leave')
    a.add_argument('employee'); a.add_argument('date'); a.add_argument('start', type=int); a.add_argument('end', type=int)
    a = sub.add_parser('message', help='自然语言请假；配置 DEEPSEEK_API_KEY 后调用 DeepSeek，否则使用有限格式')
    a.add_argument('text'); a.add_argument('--today', default=datetime.now().strftime('%Y-%m-%d'))
    a = sub.add_parser('reply')
    a.add_argument('event'); a.add_argument('employee'); a.add_argument('answer', choices=['yes', 'no']); a.add_argument('--reason', default='')
    a = sub.add_parser('approve', help='记录店长决定；不会把未解决缺口标记为完成')
    a.add_argument('event'); a.add_argument('decision', choices=['yes', 'no'])
    args = p.parse_args()
    s = seed() if args.command == 'reset' or not STATE.exists() else json.loads(STATE.read_text(encoding='utf-8'))
    try:
        if args.command == 'leave':
            leave(s, args.employee, args.date, args.start, args.end)
        elif args.command == 'message':
            apply_message(s, args.text, args.today)
        elif args.command == 'reply':
            reply(s, args.event, args.employee, args.answer, args.reason)
        elif args.command == 'approve':
            ev = next(x for x in s['events'] if x['id'] == args.event)
            if ev['status'] != '待店长审批':
                raise ValueError('该事件不处于待审批状态')
            ev['status'] = '待借调落实' if args.decision == 'yes' else '未解决'
            log(s, '%s 店长%s应急提案，缺口仍待解决' % (args.event, '批准' if args.decision == 'yes' else '拒绝'))
        if args.command and args.command != 'show':
            save(s)
        show(s)
    except (ValueError, StopIteration) as exc:
        p.exit(2, '操作失败，未保存更改：%s\n' % (str(exc) or '找不到员工或事件'))


if __name__ == '__main__':
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8')
        sys.stderr.reconfigure(encoding='utf-8')
    main()
