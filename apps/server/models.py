from flask_sqlalchemy import SQLAlchemy
from datetime import datetime, timedelta, timezone
import hashlib
import secrets
from werkzeug.security import generate_password_hash, check_password_hash

from currency import currency_amount_value

db = SQLAlchemy()


def _hash_token_value(token):
    """Hash one-time tokens before storing them at rest."""
    return hashlib.sha256(token.encode()).hexdigest()


def _hash_password_reset_token(token):
    """Derive a deterministic, expensive hash for password reset tokens."""
    return hashlib.scrypt(
        token.encode(),
        salt=b"billmanager-password-reset-token",
        n=2**14,
        r=8,
        p=1,
        dklen=32,
    ).hex()


def _token_lookup_filter(column, token):
    """Match only the hashed-at-rest representation of a one-time token."""
    return column == _hash_token_value(token)


def _token_matches(stored_token, provided_token):
    """Compare a raw one-time token with its hashed-at-rest representation."""
    if not stored_token or not provided_token:
        return False
    provided_hash = _hash_token_value(provided_token)
    return secrets.compare_digest(stored_token, provided_hash)

# Association table for User-Database access (Tenancy)
user_database_access = db.Table('user_database_access',
    db.Column('user_id', db.Integer, db.ForeignKey('users.id'), primary_key=True),
    db.Column('database_id', db.Integer, db.ForeignKey('databases.id'), primary_key=True)
)

class SecurityConfirmation(db.Model):
    """Isolated, single-use proof for a sensitive action (never a login token)."""
    __tablename__ = 'security_confirmations'
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='CASCADE'), nullable=False)
    token_hash = db.Column(db.String(64), unique=True, nullable=False)
    purpose = db.Column(db.String(40), nullable=False)
    code_hash = db.Column(db.String(256), nullable=True)
    identity_hash = db.Column(db.String(64), nullable=False)
    attempts = db.Column(db.Integer, nullable=False, default=0)
    expires_at = db.Column(db.DateTime, nullable=False)
    used = db.Column(db.Boolean, nullable=False, default=False)


class User(db.Model):
    __tablename__ = 'users'
    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(80), unique=True, nullable=False)
    password_hash = db.Column(db.String(256), nullable=True)  # Nullable for OIDC-only users
    auth_provider = db.Column(db.String(20), default='local')  # local, google, apple, microsoft, oidc
    role = db.Column(db.String(20), default='user')
    password_change_required = db.Column(db.Boolean, default=False)
    change_token = db.Column(db.String(64), nullable=True)
    change_token_expires = db.Column(db.DateTime, nullable=True)
    created_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc))
    last_login_at = db.Column(db.DateTime, nullable=True, index=True)
    # When the account owner was last emailed about removal for inactivity.
    inactivity_warned_at = db.Column(db.DateTime, nullable=True)
    currency = db.Column(db.String(3), nullable=False, default="USD", server_default="USD")

    # SaaS multi-tenancy: track which admin created this user (null for self-registered admins)
    created_by_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True)

    # Email and verification (for SaaS registration)
    email = db.Column(db.String(255), unique=True, nullable=True)
    email_verified_at = db.Column(db.DateTime, nullable=True)
    email_verification_token = db.Column(db.String(64), nullable=True)
    email_verification_expires = db.Column(db.DateTime, nullable=True)

    # Password reset
    password_reset_token = db.Column(db.String(64), nullable=True)
    password_reset_expires = db.Column(db.DateTime, nullable=True)

    # Trial tracking
    trial_ends_at = db.Column(db.DateTime, nullable=True)
    # Random UUID passed to the App Store (appAccountToken) and Google Play
    # (obfuscatedAccountId) so store purchases bind to exactly one account.
    store_account_token = db.Column(db.String(36), unique=True, nullable=True)

    # Telemetry consent (for existing users opt-out notification)
    telemetry_notice_shown_at = db.Column(db.DateTime, nullable=True)
    telemetry_opt_out = db.Column(db.Boolean, default=False)

    # Relationships
    accessible_databases = db.relationship('Database', secondary=user_database_access, backref='users')
    created_by = db.relationship('User', remote_side='User.id', foreign_keys=[created_by_id], backref='created_users')

    @property
    def is_account_owner(self):
        """Check if this user is an account owner (self-registered admin, not a sub-user)"""
        return self.role == 'admin' and self.created_by_id is None

    @property
    def account_owner(self):
        """Get the account owner for this user (self if admin, or the admin who created them)"""
        if self.is_account_owner:
            return self
        if self.created_by_id:
            return db.session.get(User, self.created_by_id)
        return None

    def set_password(self, password):
        """Hash password using werkzeug's secure method (pbkdf2:sha256)."""
        self.password_hash = generate_password_hash(password)

    def check_password(self, password):
        """Verify password against the current Werkzeug password hash."""
        # OIDC-only users have no password
        if not self.password_hash:
            return False
        return check_password_hash(self.password_hash, password)

    def generate_email_verification_token(self):
        """Generate a secure token for email verification (24 hour expiry)"""
        token = secrets.token_urlsafe(32)
        self.email_verification_token = _hash_token_value(token)
        self.email_verification_expires = datetime.now(timezone.utc) + timedelta(hours=24)
        return token

    def generate_password_reset_token(self):
        """Generate a secure token for password reset (1 hour expiry)"""
        token = secrets.token_urlsafe(32)
        self.password_reset_token = _hash_password_reset_token(token)
        self.password_reset_expires = datetime.now(timezone.utc) + timedelta(hours=1)
        return token

    def generate_change_token(self, expires_in):
        """Generate a secure token for mandatory password change flows."""
        token = secrets.token_hex(32)
        self.change_token = _hash_token_value(token)
        self.change_token_expires = datetime.now(timezone.utc) + expires_in
        return token

    def verify_email_token(self, token):
        """Verify the email verification token using constant-time comparison"""
        if not self.email_verification_token or not self.email_verification_expires:
            return False
        if not _token_matches(self.email_verification_token, token):
            return False
        # Normalize comparison (database may return naive datetimes)
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        expires = self.email_verification_expires.replace(tzinfo=None) if self.email_verification_expires.tzinfo else self.email_verification_expires
        if now > expires:
            return False
        return True

    def verify_password_reset_token(self, token):
        """Verify the password reset token using constant-time comparison"""
        if not self.password_reset_token or not self.password_reset_expires:
            return False
        password_reset_hash = _hash_password_reset_token(token)
        if not secrets.compare_digest(self.password_reset_token, password_reset_hash):
            return False
        # Normalize comparison (database may return naive datetimes)
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        expires = self.password_reset_expires.replace(tzinfo=None) if self.password_reset_expires.tzinfo else self.password_reset_expires
        if now > expires:
            return False
        return True

    def verify_change_token(self, token):
        """Verify a password-change token using constant-time comparison."""
        if not self.change_token or not self.change_token_expires:
            return False
        if not _token_matches(self.change_token, token):
            return False
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        expires = self.change_token_expires.replace(tzinfo=None) if self.change_token_expires.tzinfo else self.change_token_expires
        if now > expires:
            return False
        return True

    @classmethod
    def find_by_email_verification_token(cls, token):
        return cls.query.filter(_token_lookup_filter(cls.email_verification_token, token)).first()

    @classmethod
    def find_by_password_reset_token(cls, token):
        token_hash = _hash_password_reset_token(token)
        return cls.query.filter(cls.password_reset_token == token_hash).first()

    @classmethod
    def find_by_change_token(cls, token):
        return cls.query.filter(_token_lookup_filter(cls.change_token, token)).first()

    @property
    def is_email_verified(self):
        return self.email_verified_at is not None

    @property
    def is_trial_active(self):
        if not self.trial_ends_at:
            return False
        # Normalize comparison (database may return naive datetimes)
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        trial_end = self.trial_ends_at.replace(tzinfo=None) if self.trial_ends_at.tzinfo else self.trial_ends_at
        return now < trial_end

    @property
    def has_active_subscription(self):
        """Check if user has an active subscription"""
        if not hasattr(self, 'subscription') or not self.subscription:
            return False
        return self.subscription.status in ('active', 'trialing')

class Database(db.Model):
    __tablename__ = 'databases'
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(50), unique=True, nullable=False)
    display_name = db.Column(db.String(100), nullable=False)
    description = db.Column(db.String(255))
    created_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc))

    # Owner tracking for SaaS multi-tenancy (which admin owns this database)
    owner_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True)

    # Relationships
    bills = db.relationship('Bill', backref='database', lazy=True, cascade="all, delete-orphan")
    category_budgets = db.relationship('CategoryBudget', backref='database', lazy=True, cascade="all, delete-orphan")
    owner = db.relationship('User', foreign_keys=[owner_id], backref='owned_databases')

class Bill(db.Model):
    __tablename__ = 'bills'
    id = db.Column(db.Integer, primary_key=True)
    database_id = db.Column(db.Integer, db.ForeignKey('databases.id'), nullable=False)
    name = db.Column(db.String(100), nullable=False)
    amount = db.Column(db.Float, nullable=True)
    is_variable = db.Column(db.Boolean, default=False)
    frequency = db.Column(db.String(50), nullable=False) # monthly, weekly, etc.
    due_date = db.Column(db.String(10), nullable=False) # YYYY-MM-DD
    type = db.Column(db.String(20), default='expense') # expense or deposit
    account = db.Column(db.String(100))
    icon = db.Column(db.String(50))
    auto_pay = db.Column(db.Boolean, default=False)
    reminder_enabled = db.Column(db.Boolean, default=True)
    reminder_days = db.Column(db.String(100), default='0,1,3,7')
    
    # Legacy/Advanced Frequency Support
    frequency_type = db.Column(db.String(20), default='simple')
    frequency_config = db.Column(db.Text, default='{}') # JSON string
    archived = db.Column(db.Boolean, default=False)
    
    category = db.Column(db.String(50))
    notes = db.Column(db.Text)
    last_updated = db.Column(db.DateTime, default=datetime.utcnow, onupdate=lambda: datetime.now(timezone.utc))

    # Relationships
    payments = db.relationship('Payment', backref='bill', lazy=True, cascade="all, delete-orphan")

class Payment(db.Model):
    __tablename__ = 'payments'
    id = db.Column(db.Integer, primary_key=True)
    bill_id = db.Column(db.Integer, db.ForeignKey('bills.id'), nullable=False)
    amount = db.Column(db.Float, nullable=False)
    payment_date = db.Column(db.String(10), nullable=False) # YYYY-MM-DD
    notes = db.Column(db.Text)
    share_id = db.Column(db.Integer, db.ForeignKey('bill_shares.id', ondelete='SET NULL'), nullable=True)  # For shared bill payments
    created_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc))
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=lambda: datetime.now(timezone.utc))

    # Relationship to share (for shared bill payments)
    share = db.relationship('BillShare', backref=db.backref('payments', lazy=True))


class ClientMutation(db.Model):
    """Durable replay record for an authenticated offline mutation."""

    __tablename__ = 'client_mutations'

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(
        db.Integer,
        db.ForeignKey('users.id', ondelete='CASCADE'),
        nullable=False,
    )
    database_id = db.Column(
        db.Integer,
        db.ForeignKey('databases.id', ondelete='CASCADE'),
        nullable=False,
    )
    client_mutation_id = db.Column(db.String(36), nullable=False)
    operation = db.Column(db.String(100), nullable=False)
    request_hash = db.Column(db.String(64), nullable=False)
    response_status = db.Column(db.Integer, nullable=False)
    response_body = db.Column(db.Text, nullable=False)
    created_at = db.Column(
        db.DateTime,
        default=lambda: datetime.now(timezone.utc),
        nullable=False,
    )

    __table_args__ = (
        db.UniqueConstraint(
            'user_id',
            'database_id',
            'client_mutation_id',
            name='uq_client_mutation_scope',
        ),
        db.Index('idx_client_mutations_created_at', 'created_at'),
    )


class CategoryBudget(db.Model):
    """Monthly budget target for one spending category inside a bill group."""
    __tablename__ = 'category_budgets'

    id = db.Column(db.Integer, primary_key=True)
    database_id = db.Column(
        db.Integer,
        db.ForeignKey('databases.id', ondelete='CASCADE'),
        nullable=False,
    )
    category = db.Column(db.String(50), nullable=False)
    monthly_limit = db.Column(db.Float, nullable=False)
    created_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc))
    updated_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc), onupdate=lambda: datetime.now(timezone.utc))

    __table_args__ = (
        db.UniqueConstraint('database_id', 'category', name='uq_category_budget_database_category'),
        db.Index('idx_category_budgets_database_id', 'database_id'),
    )


class RefreshToken(db.Model):
    """Stores refresh tokens for JWT authentication (mobile apps)"""
    __tablename__ = 'refresh_tokens'
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    token_hash = db.Column(db.String(64), nullable=False, unique=True)
    expires_at = db.Column(db.DateTime, nullable=False)
    revoked = db.Column(db.Boolean, default=False)
    created_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc))

    # Track device/client info for token management
    device_info = db.Column(db.String(255), nullable=True)

    # Relationship
    user = db.relationship('User', backref=db.backref('refresh_tokens', lazy=True))


class UserDevice(db.Model):
    """Stores registered devices for push notifications"""
    __tablename__ = 'user_devices'
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(
        db.Integer,
        db.ForeignKey('users.id', ondelete='CASCADE'),
        nullable=False,
    )

    # Device identification
    device_id = db.Column(db.String(255), nullable=False)  # Unique device identifier
    device_name = db.Column(db.String(100), nullable=True)  # User-friendly name (e.g., "iPhone 15")
    platform = db.Column(db.String(20), nullable=False)  # ios, android, web, desktop

    # Push notification tokens
    push_token = db.Column(db.String(500), nullable=True)  # FCM/APNS token
    push_provider = db.Column(db.String(20), nullable=True)  # fcm, apns, expo

    # Device metadata
    app_version = db.Column(db.String(20), nullable=True)
    os_version = db.Column(db.String(50), nullable=True)
    last_active_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc))
    created_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc))

    # Notification preferences (JSON string)
    notification_settings = db.Column(db.Text, default='{}')

    # Relationship
    user = db.relationship('User', backref=db.backref('devices', lazy=True))

    # Unique constraint: one device_id per user
    __table_args__ = (
        db.UniqueConstraint('user_id', 'device_id', name='uq_user_device'),
    )


class UserInvite(db.Model):
    """Stores pending user invitations"""
    __tablename__ = 'user_invites'
    id = db.Column(db.Integer, primary_key=True)
    email = db.Column(db.String(255), nullable=False)
    token = db.Column(db.String(64), unique=True, nullable=False)
    role = db.Column(db.String(20), default='user')
    invited_by_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    database_ids = db.Column(db.String(255), default='')  # Comma-separated list of database IDs
    expires_at = db.Column(db.DateTime, nullable=False)
    accepted_at = db.Column(db.DateTime, nullable=True)
    created_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc))

    # Relationship
    invited_by = db.relationship('User', backref=db.backref('sent_invites', lazy=True))

    def set_token(self, token=None):
        raw_token = token or secrets.token_urlsafe(32)
        self.token = _hash_token_value(raw_token)
        return raw_token

    def verify_token(self, token):
        return _token_matches(self.token, token)

    @classmethod
    def find_by_token(cls, token):
        return cls.query.filter(_token_lookup_filter(cls.token, token)).first()

    @property
    def is_expired(self):
        # Normalize comparison (database may return naive datetimes)
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        expires = self.expires_at.replace(tzinfo=None) if self.expires_at.tzinfo else self.expires_at
        return now > expires

    @property
    def is_accepted(self):
        return self.accepted_at is not None

    @property
    def is_valid(self):
        return not self.is_expired and not self.is_accepted


class Subscription(db.Model):
    """Stores Stripe subscription information for billing"""
    __tablename__ = 'subscriptions'
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False, unique=True)

    # Stripe identifiers
    stripe_customer_id = db.Column(db.String(255), nullable=True)
    stripe_subscription_id = db.Column(db.String(255), nullable=True)

    # Plan and tier info
    plan = db.Column(db.String(50), default='early_adopter')  # Legacy: early_adopter
    tier = db.Column(db.String(20), default='free')  # free, pro (basic/plus retained for historical rows)
    billing_interval = db.Column(db.String(20), default='monthly')  # monthly, annual
    status = db.Column(db.String(50), default='trialing')  # trialing, active, canceled, past_due, unpaid

    # Billing dates
    trial_ends_at = db.Column(db.DateTime, nullable=True)
    current_period_start = db.Column(db.DateTime, nullable=True)
    current_period_end = db.Column(db.DateTime, nullable=True)
    canceled_at = db.Column(db.DateTime, nullable=True)

    created_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc))
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=lambda: datetime.now(timezone.utc))
    stripe_last_event_created = db.Column(db.Integer, nullable=True)

    # Relationship
    user = db.relationship('User', backref=db.backref('subscription', uselist=False))

    @property
    def is_active(self):
        """Check if subscription allows full access"""
        return self.status in ('active', 'trialing')

    @property
    def is_trialing(self):
        return self.status == 'trialing'

    @property
    def is_trial_expired(self):
        """Check if trial period has ended without converting to paid"""
        if self.status != 'trialing':
            return False
        if not self.trial_ends_at:
            return False
        # Normalize comparison (database may return naive datetimes)
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        trial_end = self.trial_ends_at.replace(tzinfo=None) if self.trial_ends_at.tzinfo else self.trial_ends_at
        return now > trial_end

    @property
    def effective_tier(self):
        """Get the effective tier based on subscription status"""
        # Active paid subscription gets their tier
        if self.status == 'active' and self.tier in ('pro', 'basic', 'plus'):
            return 'pro'
        # Trialing users get Pro features during trial
        if self.status == 'trialing' and not self.is_trial_expired:
            return 'pro'
        # Expired trial or no subscription = free tier
        return 'free'

    @property
    def days_until_renewal(self):
        if not self.current_period_end:
            return None
        # Normalize comparison (database may return naive datetimes)
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        period_end = self.current_period_end.replace(tzinfo=None) if self.current_period_end.tzinfo else self.current_period_end
        delta = period_end - now
        return max(0, delta.days)

    @property
    def trial_days_remaining(self):
        """Calculate days remaining in trial period"""
        if not self.trial_ends_at:
            return None
        if not self.is_trialing:
            return None
        # Normalize comparison (database may return naive datetimes)
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        trial_end = self.trial_ends_at.replace(tzinfo=None) if self.trial_ends_at.tzinfo else self.trial_ends_at
        delta = trial_end - now
        return max(0, delta.days)

    @property
    def cancel_at_period_end(self):
        """Check if subscription is canceled but active until period end"""
        # An ended subscription has no remaining period, whatever its stored end date.
        if self.status in ('canceled', 'incomplete_expired'):
            return False
        if not self.canceled_at:
            return False
        if not self.current_period_end:
            return False
        # If canceled but current period hasn't ended yet
        # Normalize comparison (database may return naive datetimes)
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        period_end = self.current_period_end.replace(tzinfo=None) if self.current_period_end.tzinfo else self.current_period_end
        return now < period_end


STORE_PROVIDERS = ('app_store', 'google_play')
# Store states that grant access while the paid period (or grace period) lasts.
STORE_ENTITLED_STATUSES = frozenset({'active', 'in_grace_period'})


def _naive_utc(value):
    if value is None:
        return None
    if value.tzinfo:
        return value.astimezone(timezone.utc).replace(tzinfo=None)
    return value


class StoreSubscription(db.Model):
    """An App Store or Google Play subscription, verified server-side.

    store_key is Apple's originalTransactionId or Google's latest purchase
    token. Status is always refreshed from the store's server API, never
    taken from the client.
    """
    __tablename__ = 'store_subscriptions'
    __table_args__ = (
        db.UniqueConstraint('provider', 'store_key', name='uq_store_subscriptions_provider_key'),
    )
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(
        db.Integer, db.ForeignKey('users.id', ondelete='CASCADE'), nullable=False, index=True
    )
    provider = db.Column(db.String(20), nullable=False)  # app_store, google_play
    store_key = db.Column(db.Text, nullable=False)
    product_id = db.Column(db.String(255), nullable=False)
    tier = db.Column(db.String(20), nullable=False, default='pro')
    billing_interval = db.Column(db.String(20), nullable=True)  # monthly, annual
    # active, in_grace_period, past_due, paused, pending, expired, revoked
    status = db.Column(db.String(30), nullable=False)
    expires_at = db.Column(db.DateTime, nullable=True)
    auto_renew = db.Column(db.Boolean, nullable=True)
    environment = db.Column(db.String(20), nullable=False, default='production')  # production, sandbox
    last_event_ms = db.Column(db.BigInteger, nullable=True)
    created_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc))
    updated_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc), onupdate=lambda: datetime.now(timezone.utc))

    user = db.relationship(
        'User', backref=db.backref('store_subscriptions', passive_deletes=True, lazy='select')
    )

    @property
    def entitles_pro(self):
        """True while the store reports a paid or grace period that has not ended."""
        if self.status not in STORE_ENTITLED_STATUSES or self.tier not in ('pro', 'basic', 'plus'):
            return False
        expires = _naive_utc(self.expires_at)
        if expires is None:
            return False
        return datetime.now(timezone.utc).replace(tzinfo=None) < expires


class StoreNotificationEvent(db.Model):
    """Durable idempotency ledger for handled App Store / Google Play notifications."""
    __tablename__ = 'store_notification_events'
    __table_args__ = (
        db.UniqueConstraint('provider', 'event_id', name='uq_store_notification_events_provider_event'),
    )
    id = db.Column(db.Integer, primary_key=True)
    provider = db.Column(db.String(20), nullable=False)
    event_id = db.Column(db.String(255), nullable=False)
    processed_at = db.Column(db.DateTime, nullable=False, default=lambda: datetime.now(timezone.utc))


class StripeWebhookEvent(db.Model):
    """Durable idempotency ledger for successfully handled Stripe events."""
    __tablename__ = 'stripe_webhook_events'
    id = db.Column(db.Integer, primary_key=True)
    event_id = db.Column(db.String(255), unique=True, nullable=False)
    event_created = db.Column(db.Integer, nullable=True)
    processed_at = db.Column(db.DateTime, nullable=False, default=lambda: datetime.now(timezone.utc))


class TelemetryLog(db.Model):
    """Tracks telemetry submissions (local tracking only, not sent to server)"""
    __tablename__ = 'telemetry_log'
    id = db.Column(db.Integer, primary_key=True)
    instance_id = db.Column(db.String(64), nullable=False)
    version = db.Column(db.String(20), nullable=True)
    deployment_mode = db.Column(db.String(20), nullable=True)  # saas, self-hosted, local-dev
    last_sent_at = db.Column(db.DateTime, nullable=False, default=lambda: datetime.now(timezone.utc))
    metrics_snapshot = db.Column(db.Text, nullable=True)  # JSON string of last metrics sent
    send_successful = db.Column(db.Boolean, default=True)
    error_message = db.Column(db.Text, nullable=True)
    created_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc))

    @property
    def days_since_last_sent(self):
        """Calculate days since last successful send"""
        if not self.last_sent_at:
            return None
        delta = datetime.now(timezone.utc) - self.last_sent_at
        return delta.days


class TelemetrySettings(db.Model):
    """Singleton instance-wide telemetry consent state."""
    __tablename__ = 'telemetry_settings'

    id = db.Column(db.Integer, primary_key=True, default=1)
    state = db.Column(db.String(20), nullable=False, default='pending')
    decided_by_user_id = db.Column(
        db.Integer,
        db.ForeignKey('users.id', ondelete='SET NULL'),
        nullable=True,
    )
    decided_at = db.Column(db.DateTime, nullable=True)
    created_at = db.Column(
        db.DateTime,
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )
    updated_at = db.Column(
        db.DateTime,
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
    )

    decided_by = db.relationship('User', foreign_keys=[decided_by_user_id])

    __table_args__ = (
        db.CheckConstraint('id = 1', name='ck_telemetry_settings_singleton'),
        db.CheckConstraint(
            "state IN ('pending', 'enabled', 'disabled')",
            name='ck_telemetry_settings_state',
        ),
    )


class BillShare(db.Model):
    """Tracks bill sharing between different users/accounts"""
    __tablename__ = 'bill_shares'
    id = db.Column(db.Integer, primary_key=True)
    bill_id = db.Column(
        db.Integer,
        db.ForeignKey('bills.id', ondelete='CASCADE'),
        nullable=False,
    )

    # Who owns the bill (the user who created the share)
    owner_user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)

    # Who the bill is shared with - supports both username (self-hosted) and email (SaaS)
    shared_with_user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True)  # Set when accepted
    shared_with_identifier = db.Column(db.String(255), nullable=False)  # username or email
    identifier_type = db.Column(db.String(20), default='username')  # 'username' or 'email'

    # Invitation handling (only needed for email-based SaaS invites)
    invite_token = db.Column(db.String(64), unique=True, nullable=True)
    status = db.Column(db.String(20), default='pending')  # pending, accepted, declined, revoked

    # Split configuration (optional)
    split_type = db.Column(db.String(20), nullable=True)  # NULL, 'percentage', 'fixed', 'equal'
    split_value = db.Column(db.Numeric(10, 2), nullable=True)  # percentage (0-100) or fixed amount

    # Timestamps
    created_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc))
    accepted_at = db.Column(db.DateTime, nullable=True)
    expires_at = db.Column(db.DateTime, nullable=True)  # Only for email invites
    recipient_paid_date = db.Column(db.DateTime, nullable=True)  # When recipient marks their portion as paid
    updated_at = db.Column(
        db.DateTime,
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
    )

    # Relationships
    bill = db.relationship('Bill', backref=db.backref('shares', lazy=True, cascade="all, delete-orphan"))
    owner = db.relationship('User', foreign_keys=[owner_user_id], backref=db.backref('owned_shares', lazy=True))
    shared_with = db.relationship('User', foreign_keys=[shared_with_user_id], backref=db.backref('received_shares', lazy=True))

    # Prevent duplicate active shares for same bill+user combination
    __table_args__ = (
        db.UniqueConstraint('bill_id', 'shared_with_identifier', name='uq_bill_share_identifier'),
    )

    @property
    def is_active(self):
        """Check if share is currently active"""
        return self.status == 'accepted'

    @property
    def is_pending(self):
        """Check if share invitation is pending and not expired"""
        if self.status != 'pending':
            return False
        if self.expires_at:
            # Normalize comparison (database may return naive datetimes)
            now = datetime.now(timezone.utc).replace(tzinfo=None)
            expires = self.expires_at.replace(tzinfo=None) if self.expires_at.tzinfo else self.expires_at
            if now > expires:
                return False
        return True

    @property
    def is_expired(self):
        """Check if share invitation has expired"""
        if not self.expires_at:
            return False
        # Normalize comparison (database may return naive datetimes)
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        expires = self.expires_at.replace(tzinfo=None) if self.expires_at.tzinfo else self.expires_at
        return now > expires

    @property
    def is_recipient_paid(self):
        """Check if recipient has marked their portion as paid"""
        return self.recipient_paid_date is not None

    def calculate_portion(self, currency="USD"):
        """Calculate the recipient's portion of the bill amount"""
        # Explicitly check for None to handle variable bills properly
        # (bills with amount=0 should proceed with calculation)
        if self.bill.amount is None:
            return None
        if not self.split_type:
            return currency_amount_value(self.bill.amount, currency)
        if self.split_type == 'equal':
            return currency_amount_value(self.bill.amount / 2, currency)
        if self.split_type == 'percentage' and self.split_value is not None:
            return currency_amount_value(
                self.bill.amount * (float(self.split_value) / 100), currency
            )
        if self.split_type == 'fixed' and self.split_value is not None:
            return currency_amount_value(
                min(float(self.split_value), self.bill.amount), currency
            )
        return currency_amount_value(self.bill.amount, currency)

    def set_invite_token(self, token=None):
        raw_token = token or secrets.token_urlsafe(32)
        self.invite_token = _hash_token_value(raw_token)
        return raw_token

    def verify_invite_token(self, token):
        return _token_matches(self.invite_token, token)

    @classmethod
    def find_by_invite_token(cls, token):
        return cls.query.filter(_token_lookup_filter(cls.invite_token, token)).first()

    @classmethod
    def cleanup_expired_shares(cls):
        """
        Delete expired pending share invitations.

        Returns dict with cleanup statistics:
        {
            'deleted_count': int,
            'oldest_deleted': datetime or None
        }
        """
        now = datetime.now(timezone.utc)

        # Find all expired pending shares
        expired_shares = cls.query.filter(
            cls.status == 'pending',
            cls.expires_at.isnot(None),
            cls.expires_at < now
        ).all()

        deleted_count = len(expired_shares)
        oldest_deleted = None

        if expired_shares:
            # Track the oldest share being deleted for logging
            oldest_deleted = min(share.created_at for share in expired_shares if share.created_at)

            # Create audit log entries and delete expired shares
            for share in expired_shares:
                # Create audit log before deleting (share_id will be NULL after deletion)
                ShareAuditLog.log_action(
                    action='expired_cleanup',
                    bill_id=share.bill_id,
                    actor_user_id=share.owner_user_id,  # System action, attribute to owner
                    share_id=None,  # Will be NULL since share is being deleted
                    affected_user_id=share.shared_with_user_id,
                    metadata={'expired_at': share.expires_at.isoformat() if share.expires_at else None, 'shared_with': share.shared_with_identifier}
                )
                db.session.delete(share)

            db.session.commit()

        return {
            'deleted_count': deleted_count,
            'oldest_deleted': oldest_deleted.isoformat() if oldest_deleted else None
        }


class ShareAuditLog(db.Model):
    """Audit log for bill share operations"""
    __tablename__ = 'share_audit_log'

    id = db.Column(db.Integer, primary_key=True)
    share_id = db.Column(db.Integer, db.ForeignKey('bill_shares.id', ondelete='SET NULL'), nullable=True)
    bill_id = db.Column(db.Integer, db.ForeignKey('bills.id'), nullable=False)
    action = db.Column(db.String(50), nullable=False)  # 'created', 'accepted', 'declined', 'revoked', 'updated', 'expired_cleanup'
    actor_user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    affected_user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True)
    extra_data = db.Column(db.Text, nullable=True)  # JSON string for additional context
    ip_address = db.Column(db.String(50), nullable=True)
    user_agent = db.Column(db.String(255), nullable=True)
    created_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc))

    # Relationships
    share = db.relationship('BillShare', backref='audit_logs', foreign_keys=[share_id])
    bill = db.relationship('Bill', backref='share_audit_logs', foreign_keys=[bill_id])
    actor = db.relationship('User', foreign_keys=[actor_user_id])
    affected_user = db.relationship('User', foreign_keys=[affected_user_id])

    @classmethod
    def log_action(cls, action, bill_id, actor_user_id, share_id=None, affected_user_id=None,
                   metadata=None, ip_address=None, user_agent=None, commit=True):
        """
        Create an audit log entry for a share operation.

        Args:
            action: Action type (e.g., 'created', 'accepted', 'declined')
            bill_id: ID of the bill being shared
            actor_user_id: ID of user performing the action
            share_id: ID of the share (optional, e.g., for creation before ID exists)
            affected_user_id: ID of user affected by action (optional)
            metadata: Dict with additional context (will be JSON-encoded)
            ip_address: IP address of actor
            user_agent: User agent string
        """
        import json
        from decimal import Decimal

        def json_serializer(obj):
            """Custom JSON serializer for types not handled by default."""
            if isinstance(obj, Decimal):
                return float(obj)
            raise TypeError(f'Object of type {type(obj)} is not JSON serializable')

        log_entry = cls(
            share_id=share_id,
            bill_id=bill_id,
            action=action,
            actor_user_id=actor_user_id,
            affected_user_id=affected_user_id,
            extra_data=json.dumps(metadata, default=json_serializer) if metadata else None,
            ip_address=ip_address,
            user_agent=user_agent
        )
        db.session.add(log_entry)
        if commit:
            db.session.commit()
        return log_entry


class TelemetrySubmission(db.Model):
    """Stores telemetry data received from BillManager installations (production server only)"""
    __tablename__ = 'telemetry_submissions'
    id = db.Column(db.Integer, primary_key=True)
    instance_id = db.Column(db.String(64), nullable=False, index=True)
    version = db.Column(db.String(20), nullable=True)
    deployment_mode = db.Column(db.String(20), nullable=True, index=True)
    installation_date = db.Column(db.String(50), nullable=True)
    metrics_json = db.Column(db.Text, nullable=True)
    platform_json = db.Column(db.Text, nullable=True)
    server_url = db.Column(db.String(255), nullable=True)  # SaaS mode only
    received_at = db.Column(db.DateTime, nullable=False, default=lambda: datetime.now(timezone.utc), index=True)

    __table_args__ = (
        db.Index('idx_instance_received', 'instance_id', 'received_at'),
    )


class OAuthAccount(db.Model):
    """Links OIDC provider accounts to BillManager users."""
    __tablename__ = 'oauth_accounts'
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='CASCADE'), nullable=False)
    provider = db.Column(db.String(20), nullable=False)  # google, apple, microsoft, oidc
    provider_user_id = db.Column(db.String(255), nullable=False)  # sub claim from ID token
    provider_email = db.Column(db.String(255), nullable=True)
    profile_data = db.Column(db.Text, nullable=True)  # JSON string
    created_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc))
    updated_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc), onupdate=lambda: datetime.now(timezone.utc))

    # Relationships
    user = db.relationship('User', backref=db.backref('oauth_accounts', lazy=True, cascade='all, delete-orphan'))

    __table_args__ = (
        db.UniqueConstraint('provider', 'provider_user_id', name='uq_oauth_provider_user'),
    )


class OAuthStateUse(db.Model):
    """Server-side, single-use OAuth transaction state."""
    __tablename__ = 'oauth_state_uses'
    id = db.Column(db.Integer, primary_key=True)
    nonce_hash = db.Column(db.String(64), nullable=False, unique=True)
    provider = db.Column(db.String(20), nullable=True)
    flow = db.Column(db.String(20), nullable=True)
    code_verifier = db.Column(db.String(255), nullable=True)
    id_token_nonce = db.Column(db.String(255), nullable=True)
    link_user_id = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='CASCADE'), nullable=True)
    redirect_uri = db.Column(db.Text, nullable=True)
    channel = db.Column(db.String(30), nullable=True)
    expires_at = db.Column(db.DateTime, nullable=False, index=True)
    consumed_at = db.Column(db.DateTime, nullable=True)
    created_at = db.Column(
        db.DateTime,
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )


class TwoFAConfig(db.Model):
    """Per-user 2FA configuration."""
    __tablename__ = 'twofa_config'
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='CASCADE'), nullable=False, unique=True)
    email_otp_enabled = db.Column(db.Boolean, default=False)
    passkey_enabled = db.Column(db.Boolean, default=False)
    recovery_codes_hash = db.Column(db.Text, nullable=True)  # JSON array of bcrypt hashes
    created_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc))
    updated_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc), onupdate=lambda: datetime.now(timezone.utc))

    # Relationships
    user = db.relationship('User', backref=db.backref('twofa_config', uselist=False, cascade='all, delete-orphan'))

    @property
    def is_enabled(self):
        return self.email_otp_enabled or self.passkey_enabled


class TwoFAChallenge(db.Model):
    """Short-lived session tokens for 2FA verification."""
    __tablename__ = 'twofa_challenges'
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='CASCADE'), nullable=False)
    token_hash = db.Column(db.String(64), nullable=False, unique=True)  # SHA-256 hash
    challenge_type = db.Column(db.String(20), nullable=False)  # email_otp, passkey
    otp_code_hash = db.Column(db.String(256), nullable=True)  # bcrypt hash of email OTP code
    attempts = db.Column(db.Integer, default=0)
    max_attempts = db.Column(db.Integer, default=5)
    expires_at = db.Column(db.DateTime, nullable=False)
    used = db.Column(db.Boolean, default=False)
    created_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc))

    # Relationships
    user = db.relationship('User', backref=db.backref('twofa_challenges', lazy=True, cascade='all, delete-orphan'))

    @property
    def is_expired(self):
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        expires = self.expires_at.replace(tzinfo=None) if self.expires_at.tzinfo else self.expires_at
        return now > expires

    @property
    def is_valid(self):
        return not self.is_expired and not self.used and self.attempts < self.max_attempts


class WebAuthnCredential(db.Model):
    """Stored passkeys for WebAuthn authentication."""
    __tablename__ = 'webauthn_credentials'
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='CASCADE'), nullable=False)
    credential_id = db.Column(db.Text, nullable=False, unique=True)  # base64url encoded
    public_key = db.Column(db.Text, nullable=False)  # base64url encoded
    sign_count = db.Column(db.Integer, default=0)
    device_name = db.Column(db.String(100), nullable=True)
    transports = db.Column(db.Text, nullable=True)  # JSON array of transport hints
    created_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc))
    last_used_at = db.Column(db.DateTime, nullable=True)

    # Relationships
    user = db.relationship('User', backref=db.backref('webauthn_credentials', lazy=True, cascade='all, delete-orphan'))
