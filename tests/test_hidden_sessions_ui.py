"""Hide and restore real synthetic sessions through the built desktop UI."""
import unittest

from playwright.sync_api import expect

from tests import test_hidden_sessions as backend, test_release125_ui as harness


class HiddenSessionsUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        harness.Release125UiTests.setUpClass()

    @classmethod
    def tearDownClass(cls):
        harness.Release125UiTests.tearDownClass()

    def app(self):
        fixture = backend.HiddenSessionTests()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        case = harness.Release125UiTests()
        self.addCleanup(case.doCleanups)
        page, errors = case.app()
        page.expose_function('visibilityAction', fixture.service.call)
        # The first poll sees the fixture storage directory and reloads the session list.
        page.evaluate("""() => {
          const invoke = window.pywebview.api.invoke;
          window.pywebview.api.invoke = async (action, payload = {}) => {
            if (['sessions', 'hidden_sessions'].includes(action))
              return {result: await window.visibilityAction(action, payload)};
            if (['state', 'set_sessions_hidden', 'settings'].includes(action)) {
              const {result} = await invoke('state');
              const state = await window.visibilityAction(action, payload);
              for (const field of ['storage_dir','session_scope','hidden_session_count','hide_help_seen','last_export_available','session_sort'])
                result[field] = state[field];
              return {result};
            }
            return invoke(action, payload);
          };
        }""")
        page.wait_for_function('() => window.__wce.state.session_scope && window.__wce.sessions.length === 3')
        return fixture, page, errors

    def test_shift_click_and_late_previous_selection_respect_newer_actions(self):
        case = harness.Release125UiTests()
        self.addCleanup(case.doCleanups)
        page, errors = case.app(last_export_sessions=['friend'])
        page.locator('#nav-sessions').click()
        page.get_by_role('button', name='批量选择', exact=True).click()
        toolbar = page.get_by_test_id('batch-selection-toolbar')
        boxes = page.locator('.batch-selection-slot[data-visible="true"]').get_by_role('checkbox')
        expect(boxes).to_have_count(4)
        page.evaluate("""() => {
          const invoke = window.pywebview.api.invoke
          window.pywebview.api.invoke = async (action, payload) => {
            if (action === 'last_export_sessions') await new Promise(resolve => window.finishLast = resolve)
            return invoke(action, payload)
          }
        }""")
        for cancel in (False, True):
            page.get_by_role('button', name='最近活跃', exact=True).click()
            page.get_by_role('menu').get_by_role('menuitem', name='上一次导出', exact=True).click()
            page.wait_for_function('() => !!window.finishLast')
            if cancel:
                toolbar.get_by_role('button', name='取消批量选择', exact=True).click()
                expect(toolbar).to_be_hidden()
            else:
                boxes.first.click()
                boxes.last.click(modifiers=['Shift'])
                expect(toolbar.get_by_text('已选择 4 项', exact=True)).to_be_visible()
            page.evaluate("""async () => {
              window.finishLast()
              delete window.finishLast
              await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))
            }""")
            if cancel:
                expect(toolbar).to_be_hidden()
            else:
                expect(toolbar.get_by_text('已选择 4 项', exact=True)).to_be_visible()
        self.assertEqual(errors, [])

    def test_delayed_restore_cannot_clear_new_search_page_or_open_dialog(self):
        case = harness.Release125UiTests()
        self.addCleanup(case.doCleanups)
        page, errors = case.app(last_export_sessions=['first'])
        page.evaluate("""() => {
          const invoke = window.pywebview.api.invoke;
          window.pywebview.api.invoke = async (action, payload) => {
            if (action === 'last_export_sessions') await new Promise(resolve => window.finishLast = resolve);
            if (action === 'sessions') return {result: Array.from({length:51}, (_, i) => ({
              username:i ? 'friend'+i : 'first', display:'好友'+i, last_time:i===50 ? 0 : 1800000000-i,
            }))};
            const response = await invoke(action,payload);
            if (action === 'state') response.result = {...response.result,storage_dir:'fixture'};
            return response;
          };
        }""")
        page.wait_for_function('() => window.__wce.sessions.length === 51')
        page.locator('#nav-sessions').click()
        search = page.get_by_placeholder('搜索会话名称')
        row = page.get_by_role('button', name='预览会话 好友50', exact=True)
        for action in ('search','page','preview','export'):
            with self.subTest(action=action):
                page.get_by_role('button', name='最近活跃', exact=True).click()
                page.get_by_role('menu').get_by_role('menuitem', name='上一次导出', exact=True).click()
                page.wait_for_function('() => !!window.finishLast')
                if action == 'search':
                    search.fill('好友50')
                elif action == 'page':
                    page.get_by_test_id('session-pagination').get_by_role('button',name='下一页').click()
                else:
                    row.get_by_role('button',name='预览' if action=='preview' else '导出',exact=True).click()
                    panel = page.locator('.moect-workspace-dialog[data-state="open"]')
                    expect(panel).to_be_visible()
                page.evaluate("""async () => {
                  window.finishLast()
                  delete window.finishLast
                  await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))
                }""")
                if action in ('preview','export'):
                    page.keyboard.press('Escape')
                    expect(panel).to_be_hidden()
                expect(page.get_by_test_id('batch-selection-toolbar')).to_be_hidden()
                expect(row).to_be_visible()
                if action == 'search':
                    expect(search).to_have_value('好友50')
                    expect(row.locator('[title^="1970-"]')).to_have_count(0)
                    search.clear()
        self.assertEqual(errors, [])

    def test_sort_by_members_export_frequency_and_message_count(self):
        case = harness.Release125UiTests()
        self.addCleanup(case.doCleanups)
        page, errors = case.app(tasks=[dict(id='ok',kind='export',status='completed',title='导出记录',count=20)])
        page.evaluate("""() => {
          const invoke = window.pywebview.api.invoke;
          window.pywebview.api.invoke = async (action, payload) => {
            if (action === 'sessions') return {result:[
              {username:'a@chatroom',display:'A',is_group:true,member_count:3},
              {username:'b@chatroom',display:'B',is_group:true,member_count:15},
              {username:'z',display:'Z'},
            ]};
            if (action === 'session_stats' && payload.scope==='account') return {result:{
              'group:a@chatroom':{successfulExportCount:1,exportedMessageCount:300},
              'friend:z':{successfulExportCount:4,exportedMessageCount:20},
            }};
            const response = await invoke(action,payload);
            if (action === 'state') response.result = {...response.result,session_scope:'account'};
            return response;
          };
        }""")
        page.wait_for_function("() => window.__wce.state.session_scope==='account' && window.__wce.sessions.length===3")
        page.locator('#nav-sessions').click()
        rows = page.locator('[aria-label^="预览会话 "]')
        previous = '最近活跃'
        for field, order in [('人数','BAZ'), ('常用导出','ZAB'), ('已导出条数','AZB')]:
            page.get_by_role('button',name=previous,exact=True).click()
            page.get_by_role('menuitem',name=field,exact=True).click()
            for index, name in enumerate(order):
                expect(rows.nth(index)).to_have_attribute('aria-label', '预览会话 '+name)
            previous = field
        page.get_by_role('button',name='切换排序方向',exact=True).click()
        expect(rows.first).to_have_attribute('aria-label','预览会话 B')
        self.assertEqual(errors, [])

    def test_clearing_search_after_hiding_last_match_keeps_sort(self):
        fixture, page, errors = self.app()
        page.locator('#nav-sessions').click()
        page.get_by_role('button', name='最近活跃', exact=True).click()
        page.get_by_role('menu').get_by_role('menuitem', name='名称', exact=True).click()
        page.wait_for_function("() => window.__wce.state.session_sort.field==='name'")
        page.get_by_placeholder('搜索会话名称').fill('friend')
        page.get_by_role('button', name='批量选择', exact=True).click()
        toolbar = page.get_by_test_id('batch-selection-toolbar')
        toolbar.get_by_role('button', name='全选当前', exact=True).click()
        expect(toolbar.get_by_text('已选择 1 项', exact=True)).to_be_visible()
        toolbar.get_by_role('button', name='隐藏', exact=True).click()
        confirm = page.get_by_role('dialog', name='隐藏会话', exact=True)
        confirm.get_by_role('button', name='确认隐藏', exact=True).click()
        page.get_by_role('button', name='清除筛选', exact=True).click()
        expect(page.get_by_role('button', name='预览会话 测试群', exact=True)).to_be_visible()
        expect(page.get_by_role('button', name='名称', exact=True)).to_be_visible()
        self.assertEqual(fixture.service.state()['session_sort']['field'], 'name')
        self.assertEqual(errors, [])

    def test_cancel_backup_picker_keeps_inflight_restore(self):
        fixture, page, errors = self.app()
        fixture.change(['friend'])
        page.wait_for_function('() => window.__wce.state.hidden_session_count === 1')
        page.evaluate("""() => {
          const invoke=window.pywebview.api.invoke;
          window.pywebview.api.invoke=async(action, payload)=>{
            if(action==='choose_archive'){ window.__cancelled=true;return {result:{cancelled:true}} }
            if(action==='sessions')await new Promise(resolve=>window.__release=resolve);
            return invoke(action,payload);
          };
        }""")
        page.locator('#nav-settings').click()
        opener=page.get_by_role('button',name='隐藏列表',exact=True)
        opener.click()
        dialog=page.get_by_role('dialog',name='隐藏列表',exact=True)
        dialog.get_by_role('checkbox',name='全选',exact=True).click()
        dialog.get_by_role('button',name='恢复所选',exact=True).click()
        expect(dialog).to_be_hidden()
        page.wait_for_function('()=>!!window.__release')
        page.get_by_role('button',name='打开已有备份',exact=True).click()
        page.wait_for_function('()=>window.__cancelled===true')
        page.evaluate('window.__release()')
        expect(opener).to_be_enabled()
        page.wait_for_function('()=>window.__wce.state.hidden_session_count===0 && window.__wce.sessions.length===3')
        self.assertEqual(errors,[])

    def test_changed_account_closes_old_preview_and_export(self):
        fixture, page, errors = self.app()
        page.locator('#nav-sessions').click()
        for action in ('preview','export'):
            with self.subTest(action=action):
                if action=='preview':
                    page.get_by_role('button',name='预览会话 同事',exact=True).click()
                else:
                    page.evaluate("window.__wce.chooseItems(['friend'])")
                panel = page.locator('.moect-workspace-dialog[data-state="open"]')
                expect(panel).to_be_visible()
                previous = page.evaluate('window.__wce.state.session_scope')
                service = fixture.service
                with service.lock:
                    service._invalidate_connections()
                    service.library = dict(service.library,wxid='wxid_other_'+action,profile={})
                page.wait_for_function('(old)=>window.__wce.state.session_scope!==old && window.__wce.sessions.length===3',arg=previous)
                expect(panel).to_be_hidden()
                self.assertFalse(page.evaluate('window.__payloads.length'))
        self.assertEqual(errors,[])

    def test_cancel_confirm_hide_remaining_and_restore_from_settings(self):
        fixture, page, errors = self.app()
        page.locator('#nav-sessions').click()
        batch = page.get_by_role('button', name='批量选择', exact=True)
        toolbar = page.get_by_test_id('batch-selection-toolbar')
        hide = toolbar.get_by_role('button', name='隐藏', exact=True)
        batch.click()
        toolbar.get_by_role('button', name='全选群', exact=True).click()
        expect(toolbar.get_by_text('已选择 1 项', exact=True)).to_be_visible()
        hide.click()
        confirm = page.get_by_role('dialog', name='隐藏会话', exact=True)
        expect(confirm.locator('.moect-dialog-surface.frosted-dialog')).to_be_visible()
        confirm.get_by_role('button', name='取消', exact=True).click()
        expect(confirm).to_be_hidden()
        self.assertFalse(fixture.service.state()['hide_help_seen'])
        self.assertEqual(fixture.rows(), fixture.original)
        hide.click()
        expect(confirm).to_be_visible()
        page.keyboard.press('Escape')
        expect(confirm).to_be_hidden()
        expect(toolbar.get_by_text('已选择 1 项', exact=True)).to_be_visible()
        hide.click()
        confirm.get_by_role('button', name='确认隐藏', exact=True).click()
        expect(toolbar).to_be_hidden()
        page.wait_for_function('() => window.__wce.sessions.length === 2 && window.__wce.state.hide_help_seen')
        self.assertEqual(set(fixture.rows()), {'friend', 'hidden'})

        batch.click()
        toolbar.get_by_role('button', name='全选当前', exact=True).click()
        hide.click()
        expect(toolbar).to_be_hidden()
        expect(confirm).to_be_hidden()
        page.wait_for_function('() => !window.__wce.sessions.length && window.__wce.state.hidden_session_count === 3')

        expect(page.get_by_text('可在「设置 → 数据来源 → 隐藏列表」中恢复会话。', exact=True)).to_be_visible()
        page.locator('#nav-settings').click()
        page.get_by_role('button', name='隐藏列表').click()
        hidden = page.get_by_role('dialog', name='隐藏列表', exact=True)
        expect(hidden.locator('.moect-dialog-surface.frosted-dialog')).to_be_visible()
        restore = hidden.get_by_role('button', name='恢复所选', exact=True)
        expect(restore).to_be_disabled()
        search = hidden.get_by_placeholder('搜索会话名称或 ID', exact=True)
        search.fill('friend')
        expect(hidden.get_by_text('同事', exact=True)).to_be_visible()
        expect(hidden.get_by_text('测试群', exact=True)).to_be_hidden()
        select_all = hidden.get_by_role('checkbox', name='全选', exact=True)
        select_all.click()
        expect(hidden.get_by_text('已选 1 项', exact=True)).to_be_visible()
        search.clear()
        expect(hidden.get_by_text('测试群', exact=True)).to_be_visible()
        expect(select_all).to_have_attribute('aria-checked', 'mixed')
        select_all.click()
        expect(hidden.get_by_text('已选 3 项', exact=True)).to_be_visible()
        restore.click()
        expect(hidden).to_be_hidden()
        page.locator('#nav-sessions').click()
        page.wait_for_function('() => window.__wce.sessions.length === 3 && window.__wce.state.hidden_session_count === 0')
        self.assertEqual(fixture.rows(), fixture.original)
        self.assertTrue(fixture.service.state()['hide_help_seen'])
        self.assertEqual(errors, [])
