"""Re-index a help article's passages when it is saved; create the starter articles after `migrate`."""
import logging

from django.conf import settings
from django.db import transaction
from django.db.models.signals import post_migrate, post_save
from django.dispatch import receiver

from . import indexing
from .models import HelpArticle

logger = logging.getLogger(__name__)


@receiver(post_save, sender=HelpArticle)
def reindex_on_save(sender, instance, raw=False, **kwargs):
    if raw or not indexing.enabled():
        return

    def run():
        try:
            indexing.index_article(HelpArticle.objects.get(pk=instance.pk))
        except HelpArticle.DoesNotExist:
            pass
        except Exception:  # saving an article must never fail because indexing did
            logger.exception("help rag: indexing article %s failed", instance.pk)

    transaction.on_commit(run)


@receiver(post_migrate)
def seed_help_articles(sender, **kwargs):
    """
    Keep the starter help articles in step with the admin guide: after every `migrate` (every deploy runs it), any
    guide entry that has no article yet is created. Existing articles are never touched. Off in tests and when
    settings.HELP_AUTO_SEED is false.
    """
    if sender.name != "apps.helpdesk" or kwargs.get("using", "default") != "default" or not getattr(settings, "HELP_AUTO_SEED", True):
        return
    from .models import HelpArticle
    from .seeding import seed
    try:
        HelpArticle.objects.exists()  # the table may not exist yet (migrating to an early migration)
        created = seed()
    except Exception:  # a failed seed must never fail a deploy
        logger.exception("help articles: automatic seeding failed")
        return
    if created:
        logger.info("help articles: %s starter article(s) created", created)
