"""Tests for the Sales Order Builds plugin.

Run from an InvenTree source checkout, with the plugin installed:

    cd src/backend/InvenTree
    INVENTREE_PLUGINS_ENABLED=True python manage.py test inventree_sales_order_builds
"""

from unittest import mock

from django.core.exceptions import ValidationError

from build.models import Build
from build.status_codes import BuildStatus
from company.models import Company
from InvenTree.unit_test import InvenTreeTestCase
from order.models import SalesOrder, SalesOrderAllocation, SalesOrderLineItem
from order.status_codes import SalesOrderStatus
from part.models import BomItem, Part
from plugin import registry
from stock.models import StockItem

SLUG = 'salesorderbuilds'


class SalesOrderBuildsTest(InvenTreeTestCase):
    """End-to-end tests against real InvenTree models."""

    @classmethod
    def setUpTestData(cls):
        """Parts, BOMs and a customer."""
        super().setUpTestData()

        if SLUG not in registry.plugins_full:
            registry.reload_plugins(full_reload=True, collect=True)
        registry.set_plugin_state(SLUG, True)

        cls.customer = Company.objects.create(name='Mine Co', is_customer=True)

        cls.wire = Part.objects.create(
            name='Wire 1.5mm', description='Wire', component=True
        )
        cls.contact = Part.objects.create(
            name='DT contact', description='Contact', component=True
        )
        cls.bolt = Part.objects.create(
            name='Bolt', description='Not an assembly', salable=True
        )

        cls.harness = Part.objects.create(
            name='Harness A', description='Harness', assembly=True, salable=True
        )
        BomItem.objects.create(part=cls.harness, sub_part=cls.wire, quantity=3)
        BomItem.objects.create(part=cls.harness, sub_part=cls.contact, quantity=4)

        cls.harness_b = Part.objects.create(
            name='Harness B', description='Harness', assembly=True, salable=True
        )
        BomItem.objects.create(part=cls.harness_b, sub_part=cls.wire, quantity=1)

    def setUp(self):
        """Validate BOMs and create a draft order."""
        super().setUp()

        self.plugin = registry.get_plugin(SLUG)
        self.assertIsNotNone(self.plugin)

        # Reset settings to defaults for every test
        for key, spec in self.plugin.SETTINGS.items():
            self.plugin.set_setting(key, spec['default'])

        self.harness.refresh_from_db()
        self.harness_b.refresh_from_db()
        self.harness.validate_bom(self.user)
        self.harness_b.validate_bom(self.user)

        self.order = SalesOrder.objects.create(
            customer=self.customer, reference='SO-0001'
        )

    # -------------------------------------------------------------- helpers

    def add_line(self, part, qty):
        """Add a line to the order."""
        return SalesOrderLineItem.objects.create(
            order=self.order, part=part, quantity=qty
        )

    def issue(self):
        """Mark the order issued (without relying on the background worker)."""
        self.order.status = SalesOrderStatus.IN_PROGRESS.value
        self.order.save()

    def run_plugin(self):
        """Process the order, executing on-commit callbacks."""
        with self.captureOnCommitCallbacks(execute=True):
            return self.plugin.process_order(self.order.pk)

    def builds(self, part=None):
        """Builds linked to the order."""
        qs = Build.objects.filter(sales_order=self.order)
        return qs.filter(part=part) if part else qs

    # ---------------------------------------------------------------- tests

    def test_builds_created_for_assemblies(self):
        """Assembly lines get builds, other lines don't; same-part lines are summed."""
        self.add_line(self.harness, 2)
        self.add_line(self.harness, 3)
        self.add_line(self.harness_b, 1)
        self.add_line(self.bolt, 10)
        self.issue()

        result = self.run_plugin()

        self.assertEqual(len(result.created), 2)
        self.assertEqual(self.builds().count(), 2)

        build = self.builds(self.harness).get()
        self.assertEqual(build.quantity, 5)
        self.assertEqual(build.status, BuildStatus.PENDING.value)
        self.assertEqual(build.title, 'Build for SO-0001')
        self.assertEqual(self.builds(self.harness_b).get().quantity, 1)

    def test_idempotent(self):
        """Running twice does not create duplicate builds."""
        self.add_line(self.harness, 2)
        self.issue()

        self.run_plugin()
        result = self.run_plugin()

        self.assertEqual(result.created, [])
        self.assertEqual(self.builds().count(), 1)

    def test_draft_order_ignored(self):
        """A pending (not issued) order gets nothing."""
        self.add_line(self.harness, 2)

        self.assertIsNone(self.run_plugin())
        self.assertEqual(self.builds().count(), 0)

    def test_unvalidated_bom_skipped(self):
        """Unvalidated BOM -> no build, reason reported."""
        self.harness.validate_bom(self.user, valid=False)
        self.add_line(self.harness, 2)
        self.add_line(self.harness_b, 1)
        self.issue()

        result = self.run_plugin()

        self.assertEqual(self.builds(self.harness).count(), 0)
        self.assertEqual(self.builds(self.harness_b).count(), 1)
        self.assertEqual(len(result.skipped), 1)
        self.assertIn('BOM', result.skipped[0][1])

    def test_bom_changed_after_validation_skipped(self):
        """Editing the BOM after validation (drift) blocks the build."""
        seal = Part.objects.create(name='Seal plug', description='Seal', component=True)
        BomItem.objects.create(part=self.harness, sub_part=seal, quantity=1)
        self.add_line(self.harness, 2)
        self.issue()

        result = self.run_plugin()

        self.assertEqual(self.builds().count(), 0)
        self.assertEqual(len(result.skipped), 1)

    def test_bom_check_can_be_disabled(self):
        """With the BOM requirement off, unvalidated assemblies still build."""
        self.harness.validate_bom(self.user, valid=False)
        self.plugin.set_setting('REQUIRE_VALID_BOM', False)
        self.add_line(self.harness, 2)
        self.issue()

        self.run_plugin()

        self.assertEqual(self.builds().count(), 1)

    def test_inactive_part_skipped(self):
        """Inactive assembly is skipped."""
        self.harness.active = False
        self.harness.save()
        self.add_line(self.harness, 1)
        self.issue()

        result = self.run_plugin()

        self.assertEqual(self.builds().count(), 0)
        self.assertIn('inactive', result.skipped[0][1])

        self.harness.active = True
        self.harness.save()

    def test_line_increase_tops_up(self):
        """Raising a line quantity on an issued order adds a top-up build."""
        line = self.add_line(self.harness, 2)
        self.issue()
        self.run_plugin()

        line.quantity = 5
        line.save()
        self.run_plugin()

        qtys = sorted(self.builds(self.harness).values_list('quantity', flat=True))
        self.assertEqual(qtys, [2, 3])

    def test_cancelled_build_replaced(self):
        """A cancelled build no longer counts, so it gets replaced."""
        self.add_line(self.harness, 2)
        self.issue()
        self.run_plugin()

        build = self.builds().get()
        build.status = BuildStatus.CANCELLED.value
        build.save()

        self.run_plugin()

        self.assertEqual(
            self.builds().exclude(status=BuildStatus.CANCELLED.value).count(), 1
        )

    def test_stock_allocation_reduces_build(self):
        """Full mode: stock already allocated to the line is not rebuilt."""
        line = self.add_line(self.harness, 5)
        item = StockItem.objects.create(part=self.harness, quantity=2)
        SalesOrderAllocation.objects.create(line=line, item=item, quantity=2)
        self.issue()

        self.run_plugin()

        self.assertEqual(self.builds().get().quantity, 3)

    def test_full_mode_ignores_free_stock(self):
        """Full mode builds to order even when free stock exists."""
        StockItem.objects.create(part=self.harness, quantity=10)
        self.add_line(self.harness, 4)
        self.issue()

        self.run_plugin()

        self.assertEqual(self.builds().get().quantity, 4)

    def test_shortfall_mode_uses_free_stock(self):
        """Shortfall mode only builds what free stock cannot cover."""
        self.plugin.set_setting('QUANTITY_MODE', 'shortfall')
        StockItem.objects.create(part=self.harness, quantity=3)
        self.add_line(self.harness, 4)
        self.add_line(self.harness_b, 2)
        StockItem.objects.create(part=self.harness_b, quantity=5)
        self.issue()

        result = self.run_plugin()

        self.assertEqual(self.builds(self.harness).get().quantity, 1)
        self.assertEqual(self.builds(self.harness_b).count(), 0)
        self.assertIn(self.harness_b, result.covered)

    def test_validation_plugin_veto(self):
        """A ValidationError from Build.save (e.g. a ValidationMixin plugin) skips just that part."""
        self.add_line(self.harness, 1)
        self.add_line(self.harness_b, 1)
        self.issue()

        real = Build.run_plugin_validation

        def veto(build):
            if build.part_id == self.harness.pk:
                raise ValidationError(
                    {'part': 'BOM does not match the design revision'}
                )
            return real(build)

        with mock.patch.object(Build, 'run_plugin_validation', veto):
            result = self.run_plugin()

        self.assertEqual(self.builds(self.harness).count(), 0)
        self.assertEqual(self.builds(self.harness_b).count(), 1)
        self.assertEqual(
            result.skipped, [(self.harness, 'BOM does not match the design revision')]
        )

    def test_long_reason_still_notifies(self):
        """A validation plugin's long reason (OMG's BOM check) - InvenTree keeps a notification in 250 characters;
        longer wasn't saved (DataError) and nobody was told."""
        from common.models import NotificationMessage

        from ..core import NOTIFICATION_LIMIT, skipped_message

        self.order.created_by = self.user
        self.order.save()
        self.add_line(self.harness, 1)
        self.issue()
        reason = (
            'OMG: the BOM was changed in InvenTree after the last OMG sync (3 lines differ) - re-sync the '
            'harness from OMG; the last sync left 2 review items unresolved - fix them and re-sync; the '
            'harness has changed in OMG since the last sync (rev 4.0 synced, OMG now rev 5.0) - re-sync'
        )

        def veto(build):
            raise ValidationError({'part': reason})

        with (
            mock.patch.object(Build, 'run_plugin_validation', veto),
            mock.patch('common.notifications.trigger_notification') as notify,
        ):
            result = self.run_plugin()
        self.assertEqual(len(result.skipped), 1)
        # what InvenTree saves (NotificationMessage)
        context = notify.call_args.kwargs['context']
        self.assertLessEqual(len(context['message']), NOTIFICATION_LIMIT)
        self.assertLessEqual(len(context['name']), NOTIFICATION_LIMIT)
        self.assertTrue(
            context['message'].startswith(
                f'No build order for {self.harness.full_name} (full reasons: Auto Builds panel) - '
            )
        )
        self.assertTrue(context['message'].endswith('\u2026'))
        self.assertLessEqual(
            NOTIFICATION_LIMIT,
            NotificationMessage._meta.get_field('message').max_length,
        )
        self.assertEqual(
            skipped_message([(self.harness, 'short')]),
            f'No build order for {self.harness.full_name} (full reasons: Auto Builds panel) - '
            f'{self.harness.full_name}: short',
        )

    def test_auto_issue(self):
        """With AUTO_ISSUE_BUILDS the new builds go into production."""
        self.plugin.set_setting('AUTO_ISSUE_BUILDS', True)
        self.add_line(self.harness, 1)
        self.issue()

        self.run_plugin()

        self.assertEqual(self.builds().get().status, BuildStatus.PRODUCTION.value)

    def test_title_template(self):
        """Title placeholders, and a broken template falls back."""
        self.plugin.set_setting('BUILD_TITLE', '{order} / {customer} / {part}')
        self.add_line(self.harness, 1)
        self.issue()
        self.run_plugin()
        self.assertEqual(self.builds().get().title, 'SO-0001 / Mine Co / Harness A')

        self.plugin.set_setting('BUILD_TITLE', '{nope}')
        self.add_line(self.harness_b, 1)
        self.run_plugin()
        self.assertEqual(self.builds(self.harness_b).get().title, 'Build for SO-0001')

    def test_events(self):
        """Event subscription and dispatch."""
        self.assertTrue(self.plugin.wants_process_event('salesorder.issued'))
        self.assertTrue(
            self.plugin.wants_process_event('order_salesorderlineitem.created')
        )
        self.assertFalse(self.plugin.wants_process_event('salesorder.completed'))

        self.plugin.set_setting('FOLLOW_LINE_CHANGES', False)
        self.assertFalse(
            self.plugin.wants_process_event('order_salesorderlineitem.saved')
        )

        line = self.add_line(self.harness, 2)
        self.issue()

        with self.captureOnCommitCallbacks(execute=True):
            self.plugin.process_event('salesorder.issued', id=self.order.pk)
        self.assertEqual(self.builds().count(), 1)

        line.quantity = 3
        line.save()
        with self.captureOnCommitCallbacks(execute=True):
            self.plugin.process_event('order_salesorderlineitem.saved', id=line.pk)
        self.assertEqual(self.builds().count(), 2)

    # ------------------------------------------------ run record, panel and API

    def last_run(self):
        """The run recorded on the order."""
        self.order.refresh_from_db()
        return self.order.get_metadata('salesorderbuilds')

    def test_run_recorded_on_order(self):
        """Every part's outcome - with the FULL reason - is stored on the order."""
        long_reason = (
            'OMG: ' + 'the harness changed in OMG since the last sync - re-sync. ' * 10
        )
        self.add_line(self.harness, 2)
        self.add_line(self.harness_b, 1)
        self.add_line(self.bolt, 5)
        StockItem.objects.create(part=self.harness_b, quantity=1)
        self.plugin.set_setting('QUANTITY_MODE', 'shortfall')
        self.issue()

        real = Build.run_plugin_validation

        def veto(build):
            if build.part_id == self.harness.pk:
                raise ValidationError({'part': long_reason})
            return real(build)

        with mock.patch.object(Build, 'run_plugin_validation', veto):
            self.run_plugin()

        run = self.last_run()
        self.assertEqual(run['trigger'], 'manual')
        self.assertEqual(run['mode'], 'shortfall')
        self.assertEqual((run['created'], run['skipped']), (0, 1))
        lines = {line['part']: line for line in run['lines']}
        self.assertEqual(set(lines), {self.harness.pk, self.harness_b.pk})  # no bolt
        self.assertEqual(lines[self.harness.pk]['status'], 'skipped')
        self.assertEqual(lines[self.harness.pk]['reason'], long_reason)  # not cut short
        self.assertEqual(lines[self.harness.pk]['to_build'], 2)
        self.assertEqual(lines[self.harness_b.pk]['status'], 'covered')
        self.assertEqual(lines[self.harness_b.pk]['free_stock'], '1')

        # fixed, run again: the record is replaced, the build is linked
        self.run_plugin()
        run = self.last_run()
        line = next(x for x in run['lines'] if x['part'] == self.harness.pk)
        build = self.builds(self.harness).get()
        self.assertEqual(
            (line['status'], line['build'], line['build_reference']),
            ('created', build.pk, build.reference),
        )

    def test_record_keeps_other_metadata(self):
        """Other plugins' metadata on the order is left alone."""
        self.order.set_metadata('other', {'keep': True})
        self.add_line(self.harness, 1)
        self.issue()
        self.run_plugin()
        self.order.refresh_from_db()
        self.assertEqual(self.order.get_metadata('other'), {'keep': True})
        self.assertIsNotNone(self.order.get_metadata('salesorderbuilds'))

    def test_event_trigger_recorded(self):
        """A run from the issued event says so."""
        self.add_line(self.harness, 1)
        self.issue()
        with self.captureOnCommitCallbacks(execute=True):
            self.plugin.process_event('salesorder.issued', id=self.order.pk)
        self.assertEqual(self.last_run()['trigger'], 'salesorder.issued')

    def api_url(self, run=False):
        return f'/plugin/salesorderbuilds/order/{self.order.pk}/' + (
            'run/' if run else ''
        )

    def test_api_get(self):
        """The panel's data: last run, linked builds, whether Run again is allowed."""
        self.add_line(self.harness, 2)
        response = self.client.get(self.api_url())
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertIsNone(data['last_run'])
        self.assertFalse(data['can_run'])  # not issued yet
        self.assertIn('issued', data['run_hint'])

        self.issue()
        self.run_plugin()
        data = self.client.get(self.api_url()).json()
        self.assertTrue(data['can_run'])
        self.assertEqual(data['order']['reference'], 'SO-0001')
        self.assertEqual(len(data['builds']), 1)
        self.assertEqual(data['builds'][0]['quantity'], 2)
        self.assertTrue(data['builds'][0]['status_text'])
        self.assertEqual(data['last_run']['lines'][0]['status'], 'created')

    def test_api_run_again(self):
        """Run again creates what's missing and records who ran it."""
        self.harness.validate_bom(self.user, valid=False)
        self.add_line(self.harness, 3)
        self.issue()
        self.run_plugin()
        self.assertEqual(self.builds().count(), 0)

        self.harness.validate_bom(self.user)  # the reason is fixed
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(
                self.api_url(run=True), {}, content_type='application/json'
            )
        self.assertEqual(response.status_code, 200, response.content)
        data = response.json()
        self.assertEqual(data['last_run']['trigger'], 'manual')
        self.assertEqual(data['last_run']['user'], self.user.username)
        self.assertEqual(data['last_run']['created'], 1)
        self.assertEqual(self.builds().get().quantity, 3)

        # again: nothing more to build, nothing duplicated
        response = self.client.post(
            self.api_url(run=True), {}, content_type='application/json'
        )
        self.assertEqual(response.json()['last_run']['lines'][0]['status'], 'covered')
        self.assertEqual(self.builds().count(), 1)

    def test_api_run_not_issued(self):
        """Run again on a draft order: refused with the reason, nothing created."""
        self.add_line(self.harness, 1)
        response = self.client.post(
            self.api_url(run=True), {}, content_type='application/json'
        )
        self.assertEqual(response.status_code, 409)
        self.assertIn('issued', response.json()['detail'])
        self.assertEqual(self.builds().count(), 0)

    def test_api_permissions(self):
        """Not logged in: refused. No permissions: can't view or run."""
        from django.contrib.auth import get_user_model

        self.add_line(self.harness, 1)
        self.issue()

        self.client.logout()
        self.assertIn(self.client.get(self.api_url()).status_code, (401, 403))
        self.assertIn(self.client.post(self.api_url(run=True)).status_code, (401, 403))

        get_user_model().objects.create_user(
            username='nobody', password='pw-nobody-123'
        )
        self.client.login(username='nobody', password='pw-nobody-123')
        self.assertEqual(self.client.get(self.api_url()).status_code, 403)
        self.assertEqual(self.client.post(self.api_url(run=True)).status_code, 403)
        self.assertEqual(self.builds().count(), 0)

    def test_api_unknown_order(self):
        """A missing order is a 404."""
        self.assertEqual(
            self.client.get('/plugin/salesorderbuilds/order/999999/').status_code, 404
        )

    def test_panel(self):
        """The panel shows on sales orders with assembly lines only."""
        panels = self.plugin.get_ui_panels(
            None, {'target_model': 'salesorder', 'target_id': self.order.pk}
        )
        self.assertEqual(panels, [])  # no assembly lines yet

        self.add_line(self.bolt, 1)
        self.assertEqual(
            self.plugin.get_ui_panels(
                None, {'target_model': 'salesorder', 'target_id': self.order.pk}
            ),
            [],
        )

        self.add_line(self.harness, 1)
        panels = self.plugin.get_ui_panels(
            None, {'target_model': 'salesorder', 'target_id': self.order.pk}
        )
        self.assertEqual(len(panels), 1)
        self.assertEqual(panels[0]['title'], 'Auto Builds')
        self.assertIn('sales_order_panel.js:renderPanel', panels[0]['source'])
        self.assertEqual(panels[0]['context']['base_url'], '/plugin/salesorderbuilds/')

        self.assertEqual(
            self.plugin.get_ui_panels(None, {'target_model': 'part', 'target_id': 1}),
            [],
        )
        self.assertEqual(
            self.plugin.get_ui_panels(
                None, {'target_model': 'salesorder', 'target_id': 'x'}
            ),
            [],
        )
