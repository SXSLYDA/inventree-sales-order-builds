"""API for the sales order's Auto Builds panel.

GET  /plugin/salesorderbuilds/order/<pk>/      the last run, and the order's build orders
POST /plugin/salesorderbuilds/order/<pk>/run/  run the plugin for the order again, now

Viewing needs permission to view sales orders; running again needs permission to add
build orders (or staff).
"""

from __future__ import annotations

from django.shortcuts import get_object_or_404

from rest_framework import permissions, status
from rest_framework.response import Response
from rest_framework.views import APIView


def _can_run(user) -> bool:
    return bool(user and (user.is_staff or user.has_perm('build.add_build')))


def order_state(order, user) -> dict:
    """What the panel shows: the order, its last run, and every build order linked to it."""
    from build.models import Build
    from order.status_codes import SalesOrderStatus

    from .core import METADATA_KEY

    builds = [
        {
            'pk': b.pk,
            'reference': b.reference,
            'part': b.part_id,
            'part_name': b.part.full_name,
            'quantity': b.quantity,
            'completed': b.completed,
            'status': b.status,
            'status_text': str(b.get_status_display()),
        }
        for b in Build.objects.filter(sales_order=order)
        .select_related('part')
        .order_by('pk')
    ]

    in_progress = order.status == SalesOrderStatus.IN_PROGRESS.value

    return {
        'order': {
            'pk': order.pk,
            'reference': order.reference,
            'status': order.status,
            'status_text': str(order.get_status_display()),
            'in_progress': in_progress,
        },
        'last_run': (order.metadata or {}).get(METADATA_KEY),
        'builds': builds,
        'can_run': in_progress and _can_run(user),
        'run_hint': ''
        if in_progress
        else 'Build orders are only created for issued (in progress) orders.',
    }


class OrderBuildsView(APIView):
    """The last run for one sales order."""

    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, pk):
        from order.models import SalesOrder

        if not (
            request.user.is_staff or request.user.has_perm('order.view_salesorder')
        ):
            return Response(
                {'detail': 'You do not have permission to view sales orders.'},
                status=status.HTTP_403_FORBIDDEN,
            )

        order = get_object_or_404(SalesOrder, pk=pk)
        return Response(order_state(order, request.user))


class OrderBuildsRunView(APIView):
    """Run the plugin for one sales order again (the panel's Run again button)."""

    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, pk):
        from order.models import SalesOrder
        from plugin import registry

        if not _can_run(request.user):
            return Response(
                {'detail': 'You need permission to add build orders to run this.'},
                status=status.HTTP_403_FORBIDDEN,
            )

        get_object_or_404(SalesOrder, pk=pk)

        plugin = registry.get_plugin('salesorderbuilds')
        if plugin is None:
            return Response(
                {'detail': 'The Sales Order Builds plugin is not active.'},
                status=status.HTTP_409_CONFLICT,
            )

        result = plugin.process_order(pk, trigger='manual', user=request.user)
        order = SalesOrder.objects.get(pk=pk)

        if result is None:
            return Response(
                {
                    'detail': 'Build orders are only created for issued (in progress) orders.',
                    **order_state(order, request.user),
                },
                status=status.HTTP_409_CONFLICT,
            )

        return Response(order_state(order, request.user))
