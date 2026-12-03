from apps.core.permissions import HasStorePermission, IsStoreMember
from rest_framework.permissions import IsAuthenticated
from rest_framework.views import APIView

from ..services import get_store_theme, reset_editing_theme, set_editing_theme


class StoreThemeView(APIView):
    permission_classes = [IsAuthenticated, IsStoreMember, HasStorePermission]
    permission_resource = "themes"

    def store_theme(self):
        return get_store_theme(self.request.store)

    # The admin edits the theme named by X-Theme-Id or ?theme= (a draft or the published one); without it, the
    # published theme. The public storefront never goes through here.
    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)
        theme_id = request.headers.get("X-Theme-Id") or request.query_params.get("theme")
        self._editing = set_editing_theme(theme_id)

    def finalize_response(self, request, response, *args, **kwargs):
        token = getattr(self, "_editing", None)
        if token is not None:
            reset_editing_theme(token)
            self._editing = None
        return super().finalize_response(request, response, *args, **kwargs)


def _float_or_none(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _int_or_none(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


