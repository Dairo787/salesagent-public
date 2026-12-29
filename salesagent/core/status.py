"""Lead pipeline states. Later phases add more (approved, site_built, contacted...)."""

DISCOVERED = "discovered"            # found by a source, not enriched yet
NEEDS_HANDLE = "needs_handle"        # no Instagram username found: resolve by hand
NOT_ON_INSTAGRAM = "not_on_instagram"  # username given but no business/creator account
ENRICHED = "enriched"                # Instagram data fetched
QUALIFIED = "qualified"              # score >= threshold, no disqualifiers
REJECTED = "rejected"                # disqualified or score too low
SITE_BUILT = "site_built"            # demo site generated, waiting for review
CONTACTED = "contacted"              # first DM sent (marked on the morning DM list)
FOLLOWED_UP = "followed_up"          # the one follow-up sent: never written to again unless they answer
REPLIED = "replied"                  # they answered: the conversation is handled by hand
CUSTOMER = "customer"                # bought: the finished site or booking page is live (`site-live`)
CANCELLED = "cancelled"              # was a customer, site taken down (`site-down`)
EMAIL_READY = "email_ready"          # UK company with a business mailbox, checked: may get the outreach email
EMAILED = "emailed"                  # outreach email sent (never on the DM list too)
DO_NOT_CONTACT = "do_not_contact"    # never touch again

ALL = [DISCOVERED, NEEDS_HANDLE, NOT_ON_INSTAGRAM, ENRICHED, QUALIFIED, REJECTED, SITE_BUILT, CONTACTED, FOLLOWED_UP,
       REPLIED, EMAIL_READY, EMAILED, CUSTOMER, CANCELLED, DO_NOT_CONTACT]
CONTACTED_BEFORE = {CONTACTED, FOLLOWED_UP, REPLIED, EMAILED, CUSTOMER, CANCELLED, DO_NOT_CONTACT}
