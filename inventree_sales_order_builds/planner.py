"""Work out which build orders a sales order needs, and create them.

The logic is kept apart from the plugin class so it can be tested and reused.

Builds are planned per *part*, not per line, because InvenTree links a build
order to a sales order (not to a sales order line). Several lines for the same
part are added together.

The calculation is idempotent - running it again for the same order only
creates builds for quantity that is not already covered:

    outstanding = ordered quantity
                - quantity allocated or shipped from stock that did NOT come
                  from a build linked to this sales order
                - quantity of existing (non-cancelled) builds linked to this
                  sales order for the part
                - free stock (only in "shortfall" mode)
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db.models import Sum
from django.db.models.functions import Coalesce

import structlog

logger = structlog.get_logger('inventree')

MODE_FULL = 'full'
MODE_SHORTFALL = 'shortfall'


@dataclass
class PlanOptions:
    """Options that control how builds are planned and created."""

    mode: str = MODE_FULL
    require_valid_bom: bool = True
    require_active: bool = True
    require_locked: bool = False
    title_template: str = 'Build for {order}'


@dataclass
class PartPlan:
    """The build requirement for a single part on a sales order."""

    part: object
    ordered: Decimal = Decimal(0)
    from_stock: Decimal = Decimal(0)
    existing_builds: Decimal = Decimal(0)
    free_stock: Decimal = Decimal(0)
    skip_reason: str | None = None

    @property
    def to_build(self) -> int:
        """Quantity to build (rounded up, as build quantity is an integer)."""
        qty = self.ordered - self.from_stock - self.existing_builds - self.free_stock
        return max(math.ceil(qty), 0)


@dataclass
class PlanResult:
    """Outcome of processing one sales order."""

    created: list = field(default_factory=list)  # Build instances
    skipped: list = field(default_factory=list)  # (part, reason) tuples
    covered: list = field(default_factory=list)  # parts already fully covered
    lines: list = field(
        default_factory=list
    )  # one JSON-able record per part (see line_record)

    @property
    def has_problems(self) -> bool:
        """True if any assembly line was skipped."""
        return bool(self.skipped)


def _qty(value) -> str:
    """A quantity as plain text: 10, 2.5 (never 1E+1)."""
    return format(Decimal(value).normalize(), 'f')


def line_record(plan: PartPlan, status: str, reason: str = '', build=None) -> dict:
    """What happened to one part, as stored on the sales order and shown in its panel.

    status: 'created' (a build was made), 'skipped' (it couldn't be - see reason) or 'covered'
    (nothing more to build).
    """
    return {
        'part': plan.part.pk,
        'part_name': plan.part.full_name,
        'status': status,
        'reason': reason,
        'ordered': _qty(plan.ordered),
        'from_stock': _qty(plan.from_stock),
        'existing_builds': _qty(plan.existing_builds),
        'free_stock': _qty(plan.free_stock),
        'to_build': plan.to_build,
        'build': build.pk if build else None,
        'build_reference': build.reference if build else '',
    }


def check_part(part, options: PlanOptions) -> str | None:
    """Return a reason the part must not be built automatically, or None if it is fine."""
    if options.require_active and not part.active:
        return 'Part is inactive'

    if part.is_template:
        return 'Part is a template - pick a variant on the sales order'

    if options.require_locked and not part.locked:
        return 'Part is not locked'

    if options.require_valid_bom:
        if not part.get_bom_items().exists():
            return 'Part has no BOM'
        if not part.is_bom_valid():
            return 'BOM has not been validated (or has changed since it was validated)'

    return None


def plan_order(order, options: PlanOptions) -> list[PartPlan]:
    """Build a PartPlan for every assembly part on the sales order."""
    from build.models import Build
    from build.status_codes import BuildStatus
    from order.models import SalesOrderAllocation

    plans: dict[int, PartPlan] = {}

    lines = order.lines.filter(
        part__isnull=False, part__assembly=True, part__virtual=False
    ).select_related('part')

    for line in lines:
        plan = plans.setdefault(line.part.pk, PartPlan(part=line.part))
        plan.ordered += Decimal(line.quantity)

    for plan in plans.values():
        part = plan.part

        # Stock allocated or shipped to this order that came from somewhere
        # other than a build for this order (i.e. existing stock).
        plan.from_stock = (
            SalesOrderAllocation.objects.filter(line__order=order, line__part=part)
            .exclude(item__build__sales_order=order)
            .aggregate(total=Coalesce(Sum('quantity'), Decimal(0)))['total']
        )

        # Builds already raised for this order (any state except cancelled).
        plan.existing_builds = Decimal(
            Build.objects.filter(sales_order=order, part=part)
            .exclude(status=BuildStatus.CANCELLED.value)
            .aggregate(total=Coalesce(Sum('quantity'), 0))['total']
        )

        if options.mode == MODE_SHORTFALL:
            plan.free_stock = Decimal(part.available_stock)

        plan.skip_reason = check_part(part, options)

    return list(plans.values())


def _build_title(order, part, options: PlanOptions) -> str:
    """Format the build title from the template, falling back on a bad template."""
    try:
        title = options.title_template.format(
            order=order.reference,
            customer=order.customer.name if order.customer else '',
            part=part.full_name,
        )
    except (KeyError, IndexError, ValueError):
        title = f'Build for {order.reference}'

    return title[:100]


def create_builds(order, options: PlanOptions) -> PlanResult:
    """Create any build orders the sales order still needs.

    Each build is created in its own savepoint, so one failure (for example a
    validation plugin rejecting the build) does not stop the others.
    """
    from django.db import transaction

    from build.models import Build
    from build.status_codes import BuildStatus

    result = PlanResult()

    for plan in plan_order(order, options):
        qty = plan.to_build

        if qty <= 0:
            result.covered.append(plan.part)
            result.lines.append(line_record(plan, 'covered'))
            continue

        if plan.skip_reason:
            result.skipped.append((plan.part, plan.skip_reason))
            result.lines.append(line_record(plan, 'skipped', plan.skip_reason))
            continue

        try:
            with transaction.atomic():
                build = Build.objects.create(
                    part=plan.part,
                    quantity=qty,
                    sales_order=order,
                    title=_build_title(order, plan.part, options),
                    project_code=order.project_code,
                    responsible=order.responsible,
                    start_date=order.start_date,
                    target_date=order.target_date,
                    status=BuildStatus.PENDING,
                )
        except ValidationError as exc:
            # e.g. a validation plugin rejected the build, or InvenTree's own
            # "require valid BOM / active / locked part" settings
            reason = '; '.join(_flatten_errors(exc)) or str(exc)
            result.skipped.append((plan.part, reason))
            result.lines.append(line_record(plan, 'skipped', reason))
            logger.warning(
                'Sales order build not created',
                order=order.reference,
                part=plan.part.pk,
                error=reason,
            )
            continue

        result.created.append(build)
        result.lines.append(line_record(plan, 'created', build=build))

    return result


def _flatten_errors(exc: ValidationError) -> list[str]:
    """Turn a ValidationError into a flat list of messages."""
    if hasattr(exc, 'message_dict'):
        return [f'{msg}' for msgs in exc.message_dict.values() for msg in msgs]
    return [str(m) for m in exc.messages]
