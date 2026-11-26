"""Sales Order Builds plugin for InvenTree.

Creates build orders for the assembly lines on a sales order when the order
is issued, so build-to-order items don't have to be raised one line at a time.

Every run is recorded on the sales order (metadata key "salesorderbuilds"):
what happened to each assembly part and, for a skipped one, the full reason.
The order's "Auto Builds" panel shows it, with a "Run again" button.
"""

from __future__ import annotations

import functools

from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

import structlog

from plugin import InvenTreePlugin
from plugin.mixins import EventMixin, SettingsMixin, UrlsMixin, UserInterfaceMixin

from . import PLUGIN_VERSION
from .planner import MODE_FULL, MODE_SHORTFALL, PlanOptions, create_builds

logger = structlog.get_logger('inventree')

EVENT_ORDER_ISSUED = 'salesorder.issued'
EVENT_LINE_CREATED = 'order_salesorderlineitem.created'
EVENT_LINE_SAVED = 'order_salesorderlineitem.saved'

# Where each run is recorded on the sales order (its metadata)
METADATA_KEY = 'salesorderbuilds'
PANEL_TITLE = 'Auto Builds'


# InvenTree keeps a notification's name and message in 250-character columns - a longer one isn't saved
# (DataError), so nobody is told.
NOTIFICATION_LIMIT = 250


def _fit(text: str, limit: int = NOTIFICATION_LIMIT) -> str:
    """The text on one line, cut to the limit with an ellipsis."""
    text = ' '.join(str(text).split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + '\u2026'


def skipped_message(skipped, limit: int = NOTIFICATION_LIMIT) -> str:
    """The skipped lines in one notification message within the limit: every part named first, then the
    reasons as far as they fit - a validation plugin's reason (e.g. OMG's BOM check) can be long."""
    names = ', '.join(part.full_name for part, _reason in skipped)
    head = f'No build order for {names} (full reasons: {PANEL_TITLE} panel)'
    reasons = '; '.join(f'{part.full_name}: {reason}' for part, reason in skipped)
    return (
        _fit(f'{head} - {reasons}', limit)
        if len(head) + 3 < limit
        else _fit(head, limit)
    )


class SalesOrderBuildsPlugin(
    EventMixin, SettingsMixin, UrlsMixin, UserInterfaceMixin, InvenTreePlugin
):
    """Automatically create build orders for assemblies on sales orders."""

    NAME = 'SalesOrderBuilds'
    SLUG = 'salesorderbuilds'
    TITLE = _('Sales Order Builds')
    DESCRIPTION = _(
        'Automatically create build orders for assembly lines when a sales order is issued'
    )
    AUTHOR = 'OMG Harness'
    VERSION = PLUGIN_VERSION
    WEBSITE = 'https://github.com/SXSLYDA/inventree-sales-order-builds'
    LICENSE = 'MIT'

    MIN_VERSION = '1.0.0'

    SETTINGS = {
        'QUANTITY_MODE': {
            'name': _('Build quantity'),
            'description': _(
                'Full: build everything ordered that is not already allocated from stock '
                '(build to order). Shortfall: only build what free stock cannot cover.'
            ),
            'choices': [
                (MODE_FULL, _('Full - build to order')),
                (MODE_SHORTFALL, _('Shortfall - use free stock first')),
            ],
            'default': MODE_FULL,
        },
        'REQUIRE_VALID_BOM': {
            'name': _('Require validated BOM'),
            'description': _(
                'Only create builds for assemblies whose BOM is validated and unchanged since validation'
            ),
            'validator': bool,
            'default': True,
        },
        'REQUIRE_ACTIVE': {
            'name': _('Require active part'),
            'description': _('Skip assemblies that are marked inactive'),
            'validator': bool,
            'default': True,
        },
        'REQUIRE_LOCKED': {
            'name': _('Require locked part'),
            'description': _('Only create builds for assemblies that are locked'),
            'validator': bool,
            'default': False,
        },
        'FOLLOW_LINE_CHANGES': {
            'name': _('Follow line changes'),
            'description': _(
                'Create extra builds when lines are added or quantities increased on an issued order'
            ),
            'validator': bool,
            'default': True,
        },
        'AUTO_ISSUE_BUILDS': {
            'name': _('Issue builds'),
            'description': _(
                'Issue the new build orders straight away (lets the built-in Auto Create Builds '
                'plugin raise child builds for sub-assemblies)'
            ),
            'validator': bool,
            'default': False,
        },
        'AUTO_ALLOCATE': {
            'name': _('Auto-allocate stock'),
            'description': _(
                'Allocate available untracked component stock to the new builds. '
                'Missing stock is simply left unallocated.'
            ),
            'validator': bool,
            'default': False,
        },
        'BUILD_TITLE': {
            'name': _('Build title'),
            'description': _(
                'Title for created builds. Placeholders: {order}, {customer}, {part}'
            ),
            'default': 'Build for {order}',
        },
        'NOTIFY_SKIPPED': {
            'name': _('Notify skipped lines'),
            'description': _(
                "Notify the order's creator and responsible owner when a line could not get a build"
            ),
            'validator': bool,
            'default': True,
        },
    }

    # ------------------------------------------------------------------ events

    def wants_process_event(self, event: str) -> bool:
        """Subscribe to sales order issue and (optionally) line events."""
        if event == EVENT_ORDER_ISSUED:
            return True

        if event in (EVENT_LINE_CREATED, EVENT_LINE_SAVED):
            return bool(self.get_setting('FOLLOW_LINE_CHANGES', cache=False))

        return False

    def process_event(self, event: str, *args, **kwargs) -> None:
        """Handle a sales order or sales order line event."""
        from order.models import SalesOrder, SalesOrderLineItem

        pk = kwargs.get('id')
        if not pk:
            return

        if event == EVENT_ORDER_ISSUED:
            order_id = pk
        else:
            order_id = (
                SalesOrderLineItem.objects.filter(pk=pk)
                .values_list('order_id', flat=True)
                .first()
            )
            if not order_id:
                return

        if not SalesOrder.objects.filter(pk=order_id).exists():
            logger.error('Sales order not found', order_id=order_id, event=event)
            return

        self.process_order(order_id, trigger=event)

    # ------------------------------------------------------- panel and API

    def setup_urls(self):
        """/plugin/salesorderbuilds/order/<pk>/ (GET: last run) and .../run/ (POST: run again)."""
        from django.urls import path

        from .api import OrderBuildsRunView, OrderBuildsView

        return [
            path('order/<int:pk>/', OrderBuildsView.as_view(), name='order'),
            path('order/<int:pk>/run/', OrderBuildsRunView.as_view(), name='order-run'),
        ]

    def get_ui_panels(self, request, context: dict, **kwargs):
        """The Auto Builds panel, on sales orders that have assembly lines."""
        from order.models import SalesOrderLineItem

        context = context or {}
        if context.get('target_model') != 'salesorder':
            return []

        try:
            order_id = int(context.get('target_id'))
        except (TypeError, ValueError):
            return []

        if not SalesOrderLineItem.objects.filter(
            order_id=order_id, part__assembly=True
        ).exists():
            return []

        return [
            {
                'key': 'salesorderbuilds',
                'title': PANEL_TITLE,
                'description': 'Build orders created automatically for this order',
                'icon': 'ti:tools:outline',
                'source': self.plugin_static_file('sales_order_panel.js:renderPanel'),
                'context': {'base_url': f'/{self.base_url}'},
            }
        ]

    # --------------------------------------------------------------- the work

    def get_options(self) -> PlanOptions:
        """Read the plugin settings into PlanOptions."""
        mode = self.get_setting('QUANTITY_MODE', cache=False) or MODE_FULL
        if mode not in (MODE_FULL, MODE_SHORTFALL):
            mode = MODE_FULL

        return PlanOptions(
            mode=mode,
            require_valid_bom=bool(self.get_setting('REQUIRE_VALID_BOM', cache=False)),
            require_active=bool(self.get_setting('REQUIRE_ACTIVE', cache=False)),
            require_locked=bool(self.get_setting('REQUIRE_LOCKED', cache=False)),
            title_template=self.get_setting('BUILD_TITLE', cache=False)
            or 'Build for {order}',
        )

    def process_order(self, order_id: int, trigger: str = 'manual', user=None):
        """Create any builds the sales order still needs.

        Safe to run repeatedly (and from several workers at once): the order
        row is locked, and only uncovered quantity gets a new build.

        trigger / user: what started this run (an event name, or 'manual' from the
        panel's Run again button, with the user who pressed it) - recorded with it.

        Returns the PlanResult, or None if the order is not in progress.
        """
        from order.models import SalesOrder
        from order.status_codes import SalesOrderStatus

        options = self.get_options()

        with transaction.atomic():
            order = SalesOrder.objects.select_for_update().get(pk=order_id)

            # Only issued orders: drafts may still change, and finished or
            # cancelled orders should never get new builds.
            if order.status != SalesOrderStatus.IN_PROGRESS.value:
                return None

            result = create_builds(order, options)
            self._record_run(order, result, options, trigger, user)

            build_ids = [b.pk for b in result.created]
            if build_ids:
                transaction.on_commit(functools.partial(self._after_create, build_ids))

        logger.info(
            'Sales order builds processed',
            order=order.reference,
            created=[b.reference for b in result.created],
            skipped=[(p.full_name, r) for p, r in result.skipped],
        )

        if result.has_problems and self.get_setting('NOTIFY_SKIPPED', cache=False):
            self._notify_skipped(order, result)

        return result

    @staticmethod
    def _record_run(order, result, options, trigger, user) -> None:
        """Store this run's outcome on the order, for the panel (and anyone reading the API).

        Written with update(), not save(): saving the order would fire its own events and
        validation for nothing.
        """
        from order.models import SalesOrder

        metadata = dict(order.metadata or {})
        metadata[METADATA_KEY] = {
            'run_at': timezone.now().isoformat(),
            'trigger': trigger,
            'user': user.username if user else '',
            'mode': options.mode,
            'created': len(result.created),
            'skipped': len(result.skipped),
            'lines': result.lines,
        }
        SalesOrder.objects.filter(pk=order.pk).update(metadata=metadata)
        order.metadata = metadata

    def _after_create(self, build_ids: list[int]) -> None:
        """Issue and/or allocate the new builds once they are committed."""
        from build.models import Build
        from build.tasks import auto_allocate_build
        from InvenTree.tasks import offload_task

        issue = bool(self.get_setting('AUTO_ISSUE_BUILDS', cache=False))
        allocate = bool(self.get_setting('AUTO_ALLOCATE', cache=False))

        if not (issue or allocate):
            return

        for build in Build.objects.filter(pk__in=build_ids):
            if issue:
                try:
                    build.issue_build()
                except Exception:  # transition refused - leave it pending
                    logger.warning('Could not issue build', build=build.reference)

            if allocate:
                offload_task(auto_allocate_build, build.pk, group='build')

    def _notify_skipped(self, order, result) -> None:
        """Tell the order's creator / responsible owner which lines got no build."""
        import common.notifications
        import InvenTree.helpers_model

        targets = [t for t in (order.created_by, order.responsible) if t]
        if not targets:
            return

        logger.info(
            'Sales order lines without a build order',
            order=order.reference,
            skipped=[f'{part.full_name}: {reason}' for part, reason in result.skipped],
        )

        context = {
            'order': order,
            'name': _fit(f'Sales order {order.reference}: build orders not created'),
            'message': skipped_message(result.skipped),
            'link': InvenTree.helpers_model.construct_absolute_url(
                order.get_absolute_url()
            ),
        }

        try:
            common.notifications.trigger_notification(
                order,
                'salesorderbuilds.skipped',
                targets=targets,
                context=context,
            )
        except Exception:
            logger.exception('Could not send sales order builds notification')
