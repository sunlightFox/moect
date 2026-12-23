"""Drive the built Moments page against synthetic SQLite, including the export queue."""
import json
import sqlite3
import unittest
from contextlib import closing
from pathlib import Path

from playwright.sync_api import expect

from tests import test_moments_selection as backend, test_release125_ui as harness
from tests.test_resources import PNG


class MomentsSelectionUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        harness.Release125UiTests.setUpClass()

    @classmethod
    def tearDownClass(cls):
        harness.Release125UiTests.tearDownClass()

    def test_paging_and_selection_do_not_wait_for_or_revert_to_late_thumbnails(self):
        case = harness.Release125UiTests()
        self.addCleanup(case.doCleanups)
        page, errors = case.app()
        page.evaluate("""() => {
          const invoke = window.pywebview.api.invoke;
          window.pywebview.api.invoke = async (action, payload) => {
            if (action !== 'account_assets') return invoke(action, payload);
            const {page, deferThumbnails, momentRevision} = payload;
            const posts = Array.from({length:page === 1 ? 12 : 10}, (_, i) => {
              const key = String((page - 1) * 12 + i + 1);
              return {key, text:'动态 '+key, author:'合成', image_count:key === '1' ? 1 : 0};
            });
            if (page === 1 && !deferThumbnails && momentRevision === 'snapshot') {
              window.__photoRequests = (window.__photoRequests || 0) + 1;
              if (window.__photoRequests === 1) await new Promise(resolve => window.__finishImages = resolve);
              posts[0].thumbnails = [window.__image];
            }
            return {result:{available:true, revision:'snapshot', count:22, page, pages:2, posts,
                            pendingThumbnails:page === 1 && !!deferThumbnails}};
          };
        }""")
        page.locator('#nav-moments').click()
        page.wait_for_function("() => !!window.__finishImages")
        grid = page.locator('.moments-preview-grid')
        grid.get_by_role('checkbox', name='选择朋友圈 合成 动态 1', exact=True).click()
        nav = page.get_by_role('navigation', name='朋友圈分页')
        nav.get_by_role('button', name='下一页', exact=True).click()
        second = grid.get_by_role('checkbox', name='选择朋友圈 合成 动态 13', exact=True)
        second.click()
        page.evaluate("""() => {
          window.__finishImages();
          return new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)));
        }""")
        expect(second).to_be_visible()
        expect(second).not_to_be_checked()
        expect(grid.get_by_role('img')).to_have_count(0)
        expect(page.get_by_text('已选 20 / 22 条', exact=True)).to_be_visible()
        nav.get_by_role('button', name='上一页', exact=True).click()
        expect(grid.get_by_role('button', name='放大朋友圈图片 1', exact=True)).to_be_visible()
        self.assertEqual(page.evaluate('window.__photoRequests'), 1)
        expect(grid.get_by_role('checkbox', name='选择朋友圈 合成 动态 1', exact=True)).not_to_be_checked()
        page.get_by_role('button', name='导出所选朋友圈', exact=True).click()
        page.wait_for_function("() => window.__assetPayloads.length === 1")
        self.assertCountEqual(page.evaluate('window.__assetPayloads[0].exclude_ids'), ['1','13'])
        self.assertEqual(errors, [])

    def test_delayed_thumbnail_reload_does_not_select_every_post(self):
        case = harness.Release125UiTests()
        self.addCleanup(case.doCleanups)
        page, errors = case.app()
        page.evaluate("""() => {
          const invoke = window.pywebview.api.invoke;
          window.__media = 0;
          window.pywebview.api.invoke = async (action, payload) => {
            const response = await invoke(action, payload);
            if (action === 'state') response.result.library.data_revision = window.__media;
            if (action === 'account_assets') {
              const revision = window.__media;
              if (revision === 1) await new Promise(resolve => window.__release = resolve);
              Object.assign(response.result, {revision:'same', posts:[{key:'1',text:'A'+revision},{key:'2',text:'B'}]});
            }
            return response;
          };
        }""")
        page.locator('#nav-moments').click()
        cards = page.locator('.moments-preview-grid article')
        cards.filter(has_text='A0').get_by_role('checkbox').click()
        page.evaluate("window.__media=1")
        page.wait_for_function("()=>!!window.__release")
        page.evaluate("window.__media=2")
        expect(cards.filter(has_text='A2')).to_be_visible()
        page.evaluate("window.__release()")
        expect(cards.filter(has_text='A2').get_by_role('checkbox')).not_to_be_checked()
        expect(page.get_by_text('已选 1 / 2 条',exact=True)).to_be_visible()
        self.assertEqual(errors, [])

    def test_change_scope_open_photo_jump_and_export_only_two_picks(self):
        fixture = backend.MomentsSelectionTests()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        service = fixture.service
        digest = 'a'*32
        image = Path(service.library['account_dir'])/'cache/2026-12/Sns/Img'/digest
        image.parent.mkdir(parents=True)
        image.write_bytes(PNG)
        media = (f'<ContentObject><mediaList><media><type>2</type><url md5="{digest}"/>'
                 '</media></mediaList></ContentObject></TimelineObject>')
        with closing(sqlite3.connect(fixture.database)) as db, db:
            db.execute("UPDATE SnsTimeLine SET content=replace(content,'</TimelineObject>',?) "
                       "WHERE content LIKE '%synthetic-26%'", (media,))

        case = harness.Release125UiTests()
        self.addCleanup(case.doCleanups)
        page, errors = case.app()
        page.expose_function('momentsAction', service.call)
        page.evaluate("""() => {
          const invoke = window.pywebview.api.invoke;
          window.pywebview.api.invoke = async (action, payload = {}) =>
            ['account_assets', 'preview_media', 'export_account'].includes(action)
              ? {result: await window.momentsAction(action, payload)}
              : invoke(action, payload);
        }""")
        page.locator('#nav-moments').click()
        all_posts = page.get_by_role('checkbox', name='全选', exact=True)
        export = page.get_by_role('button', name='导出所选朋友圈', exact=True)
        page.get_by_text('已选 18 / 18 条', exact=True).wait_for()
        all_posts.click()
        expect(export).to_be_disabled()
        page.get_by_role('button', name='公共朋友圈', exact=True).click()
        page.get_by_text('已选 27 / 27 条', exact=True).wait_for()
        expect(all_posts).to_be_checked()
        all_posts.click()
        cards = page.locator('.moments-preview-grid article')
        expect(cards).to_have_count(12)
        photo = cards.filter(has_text='synthetic-26')
        photo.get_by_role('button', name='放大朋友圈图片 1', exact=True).click()
        dialog = page.get_by_role('dialog', name='图片预览', exact=True)
        expect(dialog).to_be_visible()
        page.keyboard.press('Escape')
        expect(dialog).to_be_hidden()
        expect(photo.get_by_role('checkbox')).not_to_be_checked()
        page.get_by_text('已选 0 / 27 条', exact=True).wait_for()
        photo.get_by_role('checkbox').click()
        expect(all_posts).to_have_attribute('aria-checked', 'mixed')
        def mark_left(box):
            return box.locator('.selection-checkbox-mark').bounding_box()['x']
        self.assertAlmostEqual(mark_left(all_posts), mark_left(photo.get_by_role('checkbox')), delta=1)

        nav = page.locator('nav[aria-label="朋友圈分页"]').first
        nav.get_by_role('button', name='选择页码，当前第 1 页，共 3 页', exact=True).click()
        page.get_by_role('button', name='第 3 页', exact=True).click()
        expect(cards).to_have_count(3)
        last = cards.filter(has_text='synthetic-00').get_by_role('checkbox')
        last.click()
        nav.get_by_role('button', name='上一页', exact=True).click()
        expect(cards).to_have_count(12)
        nav.get_by_role('button', name='下一页', exact=True).click()
        expect(last).to_be_checked()
        page.get_by_text('已选 2 / 27 条', exact=True).wait_for()
        # Recovery refreshes thumbnails, not the set of posts or the user's picks.
        service.library = dict(service.library, media_revision='recovered')
        service._moments_preview_cache.clear()
        page.evaluate("""() => {
          const invoke = window.pywebview.api.invoke;
          window.pywebview.api.invoke = async (action, payload) => {
            const response = await invoke(action, payload);
            if (action === 'state') response.result.library.data_revision = 'recovered';
            if (action === 'account_assets') window.__reloadedPage = response.result.page;
            return response;
          };
        }""")
        page.wait_for_function('() => !!window.__reloadedPage')
        self.assertEqual(page.evaluate('window.__reloadedPage'), 3)
        expect(last).to_be_checked()
        expect(page.get_by_text('已选 2 / 27 条', exact=True)).to_be_visible()
        export.click()
        page.locator('[aria-label="任务分类"]').wait_for()
        service.pool.submit(lambda: None).result(timeout=15)
        job, = service.config['tasks']
        self.assertEqual((job['status'], job['count']), ('completed', 2), job['detail'])
        folder = service.task_folder(job['id'])
        data = json.loads((folder/'data.json').read_text(encoding='utf8'))
        self.assertCountEqual([post['text'] for post in data['items']], ['synthetic-26', 'synthetic-00'])
        self.assertEqual(errors, [])
