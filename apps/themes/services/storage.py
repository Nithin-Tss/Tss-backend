"""
Theme file storage: the starter theme tree, the private copy's files, and the generated
settings-as-code files (config/settings_data.json, templates/<page>.json, ...).
"""
import re
from pathlib import Path

from django.db import transaction
from liquid import Environment
from liquid.exceptions import LiquidError
from rest_framework import exceptions

from .. import section_sync as sync
from ..models import ThemeFile
from ..schemas import PAGES, resolve
from ..theme_paths import check_new_path, is_private_block
from .cache import _files_cache, _files_state, _recall, _remember

STARTER_DIR = Path(__file__).resolve().parent.parent / "starter"
STARTER_VERSION = "1.0.0"

KEEP = ".keep"  # marks an empty folder (used by the code editor)
REQUIRED_FILES = {
    "layout/theme.liquid",
    "templates/index.liquid",
    "templates/product.liquid",
    "templates/collection.liquid",
    # Blog pages: a theme copied before they existed gets the starter's missing files once
    "templates/blog.liquid",
    "templates/article.liquid",
    # Pages (About us, ...)
    "templates/page.liquid",
    # The product card drawn from the section's "Product card" block
    "snippets/product-card-blocks.liquid",
    # Wishlist: one snippet with all its markup, the page and the script
    "snippets/wishlist.liquid",
    # Cart: one snippet with the icon, the drawer, the cart page and the script
    "snippets/cart.liquid",
    # Customer account & auth
    "templates/login.liquid",
    "templates/register.liquid",
    "templates/account.liquid",
    "snippets/customer-auth.liquid",
    "snippets/customer-account.liquid",
    "snippets/auth-styles.liquid",
    "snippets/auth-header.liquid",
    "snippets/auth-links.liquid",
    "snippets/auth-login-form.liquid",
    "snippets/auth-register-form.liquid",
    "snippets/auth-script.liquid",
    "snippets/account-styles.liquid",
    "snippets/account-header.liquid",
    "snippets/account-profile.liquid",
    "snippets/account-addresses.liquid",
    "snippets/account-orders.liquid",
    "snippets/account-script.liquid",
    # Checkout
    "templates/checkout.liquid",
    "sections/main-checkout.liquid",
    # Promotions is available in the customizer for existing private starter themes too
    "sections/promotions.liquid",
    # Newsletter sign-up, notice box and "Find your match" quiz
    "sections/newsletter.liquid",
    "sections/static-text.liquid",
    "sections/match-quiz.liquid",
    # Feature snippets: the collection page's heading, search, filters, toolbar and pagination, the blog's category links
    "snippets/theme-css.liquid",
    "snippets/collection-header.liquid",
    "snippets/collection-search.liquid",
    "snippets/collection-filters.liquid",
    "snippets/collection-sort.liquid",
    "snippets/collection-toolbar.liquid",
    "snippets/collection-pagination.liquid",
    "snippets/blog-filters.liquid",
    # Default theme tree (default_provisioning): required once a theme has it
    "config/settings_schema.json",
}
# Required files the starter doesn't ship: a theme without them must not trigger the starter refill below
NOT_IN_STARTER = {"config/settings_schema.json"}
MAX_FILE_BYTES = 256 * 1024
MAX_FILES = 500
_SEGMENT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")


def starter_files():
    return {
        path.relative_to(STARTER_DIR).as_posix(): path.read_text(encoding="utf-8")
        for path in sorted(STARTER_DIR.rglob("*"))
        if path.is_file() and path.suffix in (".liquid", ".css", ".js", ".json")
    }


def _new_file(theme, path, content):
    directory, _, name = path.rpartition("/")
    ext = name.rpartition(".")[2].lower() if "." in name else "liquid"
    return ThemeFile(
        theme=theme,
        file_path=path,
        file_name=name,
        directory=(directory.split("/")[0] if directory else "")[:100],
        file_type="keep" if name == KEEP else ext,
        content=content,
        is_required=path in REQUIRED_FILES,
        file_size=len(content.encode("utf-8")),
    )


def _check_liquid(content):
    # A file may carry a Shopify-style {% schema %} block (blocks/*.liquid); the Liquid
    # parser doesn't know that tag, so check the markup with it stripped out.
    markup, _, _ = sync.split(content)
    try:
        Environment().from_string(markup)
    except LiquidError as error:
        token = getattr(error, "token", None)
        line = sync.line_of(markup, token.start_index) if token is not None and token.start_index is not None else None
        message = f"Liquid error: {getattr(error, 'message', None) or error}"
        raise exceptions.ValidationError({"content": f"Line {line}: {message}" if line else message, "line": line})


def clean_path(path):
    if not isinstance(path, str):
        raise exceptions.ValidationError({"path": "Path is required."})

    path = path.strip().strip("/")
    parts = path.split("/")
    names_ok = all(_SEGMENT.match(p) for p in parts[:-1]) and (
        parts[-1] == KEEP or _SEGMENT.match(parts[-1]) or is_private_block(path)
    )

    if not path or len(path) > 500 or not names_ok:
        raise exceptions.ValidationError(
            {"path": "Use letters, numbers, dots, dashes and underscores, separated by /."}
        )
    if ".." in parts:
        raise exceptions.ValidationError({"path": "Path may not contain '..'."})

    name = parts[-1]
    allowed_exts = (".liquid", ".css", ".js", ".json")
    if name != KEEP and not any(name.lower().endswith(ext) for ext in allowed_exts):
        raise exceptions.ValidationError({"path": "Only Liquid (.liquid), CSS (.css), JavaScript (.js) and JSON (.json) files are allowed."})

    return path


def _matching(theme, path):
    """The file at `path`, or every file inside the folder `path`."""
    files = list(theme.files.filter(file_path=path))
    return files or list(theme.files.filter(file_path__startswith=path + "/"))


@transaction.atomic
def delete_path(store_theme, path):
    from .page_templates import _forget_page_template
    from .settings_data import PAGE_TEMPLATE_LIQUID, _settings_conflict

    path = (path or "").strip().strip("/")
    if path:
        _settings_conflict(store_theme, path)
    files = _matching(store_theme.theme, path) if path else []

    if not files:
        raise exceptions.NotFound("No such file or folder.")

    required = [f.file_path for f in files if f.file_path in REQUIRED_FILES]
    if required:
        raise exceptions.ValidationError(f"{required[0]} is required by the theme and can't be deleted.")

    removed_templates = [m.group(1) for f in files if (m := PAGE_TEMPLATE_LIQUID.match(f.file_path))]
    ThemeFile.objects.filter(pk__in=[f.pk for f in files]).delete()
    for key in removed_templates:
        _forget_page_template(store_theme, key)
    return len(files)


@transaction.atomic
def rename_path(store_theme, source, target):
    from .settings_data import PAGE_TEMPLATE_LIQUID, _settings_conflict

    source = (source or "").strip().strip("/")
    theme = store_theme.theme
    if source:
        _settings_conflict(store_theme, source)
    files = _matching(theme, source) if source else []

    if not files:
        raise exceptions.NotFound("No such file or folder.")

    is_folder = files[0].file_path != source
    target = target.strip().strip("/") if isinstance(target, str) else target
    # A folder target is checked through a file name inside it.
    check_new_path(clean_path(f"{target}/{KEEP}" if is_folder else target))

    moves = {
        f.file_path: target + f.file_path[len(source):] if is_folder else target
        for f in files
    }

    if any(old in REQUIRED_FILES for old in moves):
        raise exceptions.ValidationError("Required theme files can't be moved or renamed.")
    if any(PAGE_TEMPLATE_LIQUID.match(old) or PAGE_TEMPLATE_LIQUID.match(new) for old, new in moves.items()):
        raise exceptions.ValidationError(
            "Page templates can't be renamed or moved. Create a new template and delete this one."
        )
    if theme.files.filter(file_path__in=list(moves.values())).exclude(pk__in=[f.pk for f in files]).exists():
        raise exceptions.ValidationError({"target": "A file with that name already exists."})

    for f in files:
        updated = _new_file(theme, moves[f.file_path], f.content)
        f.file_path, f.file_name, f.directory, f.file_type = (
            updated.file_path, updated.file_name, updated.directory, updated.file_type,
        )
        f.save(update_fields=["file_path", "file_name", "directory", "file_type", "updated_at"])

    return moves


def theme_files(store_theme):
    """The theme's Liquid files (what the renderer loads)."""
    theme = store_theme.theme
    state = _files_state(theme)
    hit = _recall(_files_cache, theme.pk)
    if hit is None or hit[0] != state:
        hit = (state, {f.file_path: f.content for f in theme.files.order_by("file_path")})
        _remember(_files_cache, theme.pk, hit)
    return dict(hit[1])  # callers add and replace entries


def page_template_keys(custom_data):
    """The alternate page templates the store has: ["page.about", "page.contact", ...]."""
    return sorted(key for key in resolve(custom_data)["templates"] if key not in PAGES)
