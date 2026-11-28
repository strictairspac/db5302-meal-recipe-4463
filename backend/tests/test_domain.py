import copy

from src.config.settings import engine
from src.services import domain


def test_expand_and_assemble_match_original_contract(sample):
    prepared = domain._prepare(sample)
    expansion = domain.expand_recipe_paths(prepared, engine)
    report = domain.assemble_report(sample, expansion)

    assert report['metrics'] == {'已核菜单行': 2, '冻结菜单行': 1, '共用原料': 4, '需采购原料': 3}
    titles = [section['title'] for section in report['sections']]
    assert titles == ['采购备料单（已核菜单行）', '菜单行核算状态', '待修配方', '原料用量路径']

    purchase = {row['原料编号']: row for row in report['sections'][0]['rows']}
    assert purchase['M01']['需求量'] == '25.49'
    assert purchase['M01']['缺口'] == '10.49'
    assert purchase['M01']['建议包数'] == '3'
    assert purchase['M01']['建议采购量'] == '15'

    issue = report['sections'][2]['rows'][0]
    assert issue['菜单行'] == 'L03'
    assert issue['异常'] == '配方循环'
    assert issue['闭环'].startswith('试做酱（R05）')

    paths = [row for row in report['sections'][3]['rows'] if row['菜单行'] == 'L03']
    assert all(row['采购口径'] == '冻结，未计入' for row in paths)


def test_fingerprint_ignores_stock_and_packaging(sample):
    base = domain.expansion_fingerprint(domain._prepare(sample))
    changed = copy.deepcopy(sample)
    changed['ingredients'][0]['stock'] = 100
    changed['ingredients'][1]['pack'] = 9.5
    assert domain.expansion_fingerprint(domain._prepare(changed)) == base


def test_fingerprint_changes_when_ratio_changes(sample):
    base = domain.expansion_fingerprint(domain._prepare(sample))
    changed = copy.deepcopy(sample)
    changed['components'][0]['qty'] = 0.2
    assert domain.expansion_fingerprint(domain._prepare(changed)) != base


def test_fingerprint_stable_under_row_reordering(sample):
    base = domain.expansion_fingerprint(domain._prepare(sample))
    shuffled = copy.deepcopy(sample)
    shuffled['components'] = list(reversed(shuffled['components']))
    shuffled['menu'] = list(reversed(shuffled['menu']))
    assert domain.expansion_fingerprint(domain._prepare(shuffled)) == base


def test_shared_expansion_feeds_different_purchase_orders(sample):
    expansion = domain.expand_recipe_paths(domain._prepare(sample), engine)
    first = domain.assemble_report(sample, expansion)

    other = copy.deepcopy(sample)
    other['ingredients'][0]['stock'] = 25.49
    second = domain.assemble_report(other, expansion)

    first_m01 = next(row for row in first['sections'][0]['rows'] if row['原料编号'] == 'M01')
    second_m01 = next(row for row in second['sections'][0]['rows'] if row['原料编号'] == 'M01')
    assert first_m01['采购判定'] == '按包补货'
    assert second_m01['采购判定'] == '库存够用'
    assert second_m01['缺口'] == '0'
    # Path evidence is identical because the walk was shared.
    assert first['sections'][3]['rows'] == second['sections'][3]['rows']


def test_mismatched_expansion_is_rejected(sample):
    expansion = domain.expand_recipe_paths(domain._prepare(sample), engine)
    changed = copy.deepcopy(sample)
    changed['components'][0]['qty'] = 0.2
    try:
        domain.assemble_report(changed, expansion)
    except ValueError as exc:
        assert '重新展算' in str(exc)
    else:
        raise AssertionError('fingerprint mismatch must be rejected')
