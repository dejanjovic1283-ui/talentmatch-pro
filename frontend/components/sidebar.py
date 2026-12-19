from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from typing import Final

import streamlit as st
import streamlit.components.v1 as components

from auth_utils import (
    get_cached_backend_readiness,
    get_entitlement_state,
    get_profile_state,
    is_admin_user,
    is_logged_in,
    is_session_recovery_pending,
    logout_and_redirect,
    refresh_profile,
    restore_auth,
)
from components.language_selector import render_language_selector
from components.ui import apply_theme_overrides, get_display_name, get_initials, safe_html
from i18n import get_locale, t


APP_VERSION: Final[str] = "v3.0 FINAL"
THEME_KEY: Final[str] = "tm_theme"
THEMES: Final[tuple[str, ...]] = ("system", "light", "dark")
PUBLIC_API_WAKE_URL: Final[str] = "https://api.talentmatchcv.com/readyz"
AUTOMATIC_RECOVERY_WINDOW_SECONDS: Final[int] = 360


COPY: Final[dict[str, dict[str, str]]] = {
    "en": {
        "welcome": "Welcome back",
        "guest": "Guest",
        "premium": "Premium Member",
        "starter": "Starter Workspace",
        "profile_syncing": "Profile syncing",
        "unknown": "Unknown",
        "waking": "Waking up",
        "create": "Create account",
        "signin": "Sign in",
        "sync": "Sync",
        "workspace": "Workspace",
        "pro_tools": "Pro tools",
        "recruiter": "Recruiter Workspace",
        "account": "Account",
        "company": "Company",
        "administration": "Administration",
        "admin_analytics": "Admin Analytics",
        "refresh": "Refresh profile",
        "health": "System health",
        "ready": "Ready",
        "live": "Live",
        "quick": "Quick actions",
        "analyze": "Analyze CV",
        "ats": "Check ATS",
        "rewrite": "Rewrite CV",
        "appearance": "Appearance",
        "theme": "Theme",
        "system": "System",
        "light": "Light",
        "dark": "Dark",
        "owner": "Founder & Owner",
        "original": "Original SaaS Product",
        "tagline": "AI Career Intelligence Platform",
    },
    "en_us": {
        "welcome": "Welcome back",
        "guest": "Guest",
        "premium": "Premium Member",
        "starter": "Starter Workspace",
        "create": "Create account",
        "signin": "Sign in",
        "sync": "Sync",
        "workspace": "Workspace",
        "pro_tools": "Pro tools",
        "recruiter": "Recruiter Workspace",
        "account": "Account",
        "company": "Company",
        "administration": "Administration",
        "admin_analytics": "Admin Analytics",
        "refresh": "Refresh profile",
        "health": "System health",
        "ready": "Ready",
        "live": "Live",
        "quick": "Quick actions",
        "analyze": "Analyze CV",
        "ats": "Check ATS",
        "rewrite": "Rewrite CV",
        "appearance": "Appearance",
        "theme": "Theme",
        "system": "System",
        "light": "Light",
        "dark": "Dark",
        "owner": "Founder & Owner",
        "original": "Original SaaS Product",
        "tagline": "AI Career Intelligence Platform",
    },
    "sr_latn": {
        "welcome": "Dobro došli",
        "guest": "Gost",
        "premium": "Premium član",
        "starter": "Početni radni prostor",
        "profile_syncing": "Sinhronizacija profila",
        "unknown": "Nepoznato",
        "waking": "Buđenje",
        "create": "Kreirajte nalog",
        "signin": "Prijavite se",
        "sync": "Sinhronizacija",
        "workspace": "Radni prostor",
        "pro_tools": "Pro alati",
        "recruiter": "Regruterski radni prostor",
        "account": "Nalog",
        "company": "Kompanija",
        "administration": "Administracija",
        "admin_analytics": "Admin analitika",
        "refresh": "Osveži profil",
        "health": "Status sistema",
        "ready": "Spremno",
        "live": "Aktivno",
        "quick": "Brze akcije",
        "analyze": "Analiziraj CV",
        "ats": "Proveri ATS",
        "rewrite": "Prepravi CV",
        "appearance": "Izgled",
        "theme": "Tema",
        "system": "Sistemska",
        "light": "Svetla",
        "dark": "Tamna",
        "owner": "Osnivač i vlasnik",
        "original": "Originalni SaaS proizvod",
        "tagline": "AI platforma za karijeru",
    },
    "de": {
        "welcome": "Willkommen zurück",
        "guest": "Gast",
        "premium": "Premium-Mitglied",
        "starter": "Starter-Arbeitsbereich",
        "create": "Konto erstellen",
        "signin": "Anmelden",
        "sync": "Synchronisierung",
        "workspace": "Arbeitsbereich",
        "pro_tools": "Pro-Werkzeuge",
        "recruiter": "Recruiter-Arbeitsbereich",
        "account": "Konto",
        "company": "Unternehmen",
        "administration": "Administration",
        "admin_analytics": "Admin-Analysen",
        "refresh": "Profil aktualisieren",
        "health": "Systemstatus",
        "ready": "Bereit",
        "live": "Live",
        "quick": "Schnellaktionen",
        "analyze": "Lebenslauf analysieren",
        "ats": "ATS prüfen",
        "rewrite": "Lebenslauf überarbeiten",
        "appearance": "Darstellung",
        "theme": "Design",
        "system": "System",
        "light": "Hell",
        "dark": "Dunkel",
        "owner": "Gründer & Inhaber",
        "original": "Originales SaaS-Produkt",
        "tagline": "KI-Plattform für Karriereintelligenz",
    },
    "fr": {
        "welcome": "Bon retour",
        "guest": "Invité",
        "premium": "Membre Premium",
        "starter": "Espace de démarrage",
        "create": "Créer un compte",
        "signin": "Se connecter",
        "sync": "Synchronisation",
        "workspace": "Espace de travail",
        "pro_tools": "Outils Pro",
        "recruiter": "Espace recruteur",
        "account": "Compte",
        "company": "Entreprise",
        "administration": "Administration",
        "admin_analytics": "Analytique admin",
        "refresh": "Actualiser le profil",
        "health": "État du système",
        "ready": "Prêt",
        "live": "Actif",
        "quick": "Actions rapides",
        "analyze": "Analyser le CV",
        "ats": "Vérifier l’ATS",
        "rewrite": "Réécrire le CV",
        "appearance": "Apparence",
        "theme": "Thème",
        "system": "Système",
        "light": "Clair",
        "dark": "Sombre",
        "owner": "Fondateur et propriétaire",
        "original": "Produit SaaS original",
        "tagline": "Plateforme d’intelligence de carrière par IA",
    },
    "es": {
        "welcome": "Bienvenido de nuevo",
        "guest": "Invitado",
        "premium": "Miembro Premium",
        "starter": "Espacio inicial",
        "create": "Crear cuenta",
        "signin": "Iniciar sesión",
        "sync": "Sincronización",
        "workspace": "Espacio de trabajo",
        "pro_tools": "Herramientas Pro",
        "recruiter": "Espacio de reclutamiento",
        "account": "Cuenta",
        "company": "Empresa",
        "administration": "Administración",
        "admin_analytics": "Analítica de administración",
        "refresh": "Actualizar perfil",
        "health": "Estado del sistema",
        "ready": "Listo",
        "live": "Activo",
        "quick": "Acciones rápidas",
        "analyze": "Analizar CV",
        "ats": "Comprobar ATS",
        "rewrite": "Reescribir CV",
        "appearance": "Apariencia",
        "theme": "Tema",
        "system": "Sistema",
        "light": "Claro",
        "dark": "Oscuro",
        "owner": "Fundador y propietario",
        "original": "Producto SaaS original",
        "tagline": "Plataforma de inteligencia profesional con IA",
    },
    "it": {
        "welcome": "Bentornato",
        "guest": "Ospite",
        "premium": "Membro Premium",
        "starter": "Area iniziale",
        "create": "Crea account",
        "signin": "Accedi",
        "sync": "Sincronizzazione",
        "workspace": "Area di lavoro",
        "pro_tools": "Strumenti Pro",
        "recruiter": "Area recruiter",
        "account": "Account",
        "company": "Azienda",
        "administration": "Amministrazione",
        "admin_analytics": "Analisi amministratore",
        "refresh": "Aggiorna profilo",
        "health": "Stato del sistema",
        "ready": "Pronto",
        "live": "Attivo",
        "quick": "Azioni rapide",
        "analyze": "Analizza CV",
        "ats": "Controlla ATS",
        "rewrite": "Riscrivi CV",
        "appearance": "Aspetto",
        "theme": "Tema",
        "system": "Sistema",
        "light": "Chiaro",
        "dark": "Scuro",
        "owner": "Fondatore e proprietario",
        "original": "Prodotto SaaS originale",
        "tagline": "Piattaforma di intelligence professionale con IA",
    },
    "pt_br": {
        "welcome": "Bem-vindo de volta",
        "guest": "Visitante",
        "premium": "Membro Premium",
        "starter": "Espaço inicial",
        "create": "Criar conta",
        "signin": "Entrar",
        "sync": "Sincronização",
        "workspace": "Área de trabalho",
        "pro_tools": "Ferramentas Pro",
        "recruiter": "Área do recrutador",
        "account": "Conta",
        "company": "Empresa",
        "administration": "Administração",
        "admin_analytics": "Análises administrativas",
        "refresh": "Atualizar perfil",
        "health": "Status do sistema",
        "ready": "Pronto",
        "live": "Ativo",
        "quick": "Ações rápidas",
        "analyze": "Analisar CV",
        "ats": "Verificar ATS",
        "rewrite": "Reescrever CV",
        "appearance": "Aparência",
        "theme": "Tema",
        "system": "Sistema",
        "light": "Claro",
        "dark": "Escuro",
        "owner": "Fundador e proprietário",
        "original": "Produto SaaS original",
        "tagline": "Plataforma de inteligência de carreira com IA",
    },
    "nl": {
        "welcome": "Welkom terug",
        "guest": "Gast",
        "premium": "Premium-lid",
        "starter": "Starterwerkruimte",
        "create": "Account aanmaken",
        "signin": "Inloggen",
        "sync": "Synchronisatie",
        "workspace": "Werkruimte",
        "pro_tools": "Pro-tools",
        "recruiter": "Recruiterwerkruimte",
        "account": "Account",
        "company": "Bedrijf",
        "administration": "Beheer",
        "admin_analytics": "Beheerdersanalyse",
        "refresh": "Profiel vernieuwen",
        "health": "Systeemstatus",
        "ready": "Gereed",
        "live": "Actief",
        "quick": "Snelle acties",
        "analyze": "CV analyseren",
        "ats": "ATS controleren",
        "rewrite": "CV herschrijven",
        "appearance": "Weergave",
        "theme": "Thema",
        "system": "Systeem",
        "light": "Licht",
        "dark": "Donker",
        "owner": "Oprichter en eigenaar",
        "original": "Origineel SaaS-product",
        "tagline": "AI-platform voor carrière-inzichten",
    },
    "ru": {
        "welcome": "С возвращением",
        "guest": "Гость",
        "premium": "Премиум-участник",
        "starter": "Стартовое рабочее пространство",
        "create": "Создать аккаунт",
        "signin": "Войти",
        "sync": "Синхронизация",
        "workspace": "Рабочее пространство",
        "pro_tools": "Pro-инструменты",
        "recruiter": "Рабочее пространство рекрутера",
        "account": "Аккаунт",
        "company": "Компания",
        "administration": "Администрирование",
        "admin_analytics": "Админ-аналитика",
        "refresh": "Обновить профиль",
        "health": "Состояние системы",
        "ready": "Готово",
        "live": "Активно",
        "quick": "Быстрые действия",
        "analyze": "Анализировать CV",
        "ats": "Проверить ATS",
        "rewrite": "Переписать CV",
        "appearance": "Оформление",
        "theme": "Тема",
        "system": "Системная",
        "light": "Светлая",
        "dark": "Тёмная",
        "owner": "Основатель и владелец",
        "original": "Оригинальный SaaS-продукт",
        "tagline": "AI-платформа карьерной аналитики",
    },
    "zh_cn": {
        "welcome": "欢迎回来",
        "guest": "访客",
        "premium": "高级会员",
        "starter": "基础工作区",
        "create": "创建账户",
        "signin": "登录",
        "sync": "同步",
        "workspace": "工作区",
        "pro_tools": "专业工具",
        "recruiter": "招聘工作区",
        "account": "账户",
        "company": "公司",
        "administration": "管理",
        "admin_analytics": "管理员分析",
        "refresh": "刷新个人资料",
        "health": "系统状态",
        "ready": "就绪",
        "live": "在线",
        "quick": "快捷操作",
        "analyze": "分析简历",
        "ats": "检查 ATS",
        "rewrite": "改写简历",
        "appearance": "外观",
        "theme": "主题",
        "system": "跟随系统",
        "light": "浅色",
        "dark": "深色",
        "owner": "创始人兼所有者",
        "original": "原创 SaaS 产品",
        "tagline": "AI 职业智能平台",
    },
    "ar_ae": {
        "welcome": "مرحبًا بعودتك",
        "guest": "زائر",
        "premium": "عضو مميز",
        "starter": "مساحة العمل الأساسية",
        "create": "إنشاء حساب",
        "signin": "تسجيل الدخول",
        "sync": "المزامنة",
        "workspace": "مساحة العمل",
        "pro_tools": "أدوات Pro",
        "recruiter": "مساحة عمل التوظيف",
        "account": "الحساب",
        "company": "الشركة",
        "administration": "الإدارة",
        "admin_analytics": "تحليلات الإدارة",
        "refresh": "تحديث الملف الشخصي",
        "health": "حالة النظام",
        "ready": "جاهز",
        "live": "نشط",
        "quick": "إجراءات سريعة",
        "analyze": "تحليل السيرة الذاتية",
        "ats": "فحص ATS",
        "rewrite": "إعادة صياغة السيرة الذاتية",
        "appearance": "المظهر",
        "theme": "السمة",
        "system": "النظام",
        "light": "فاتح",
        "dark": "داكن",
        "owner": "المؤسس والمالك",
        "original": "منتج SaaS أصلي",
        "tagline": "منصة ذكاء مهني مدعومة بالذكاء الاصطناعي",
    },
}


def c(key: str) -> str:
    locale = get_locale()
    return COPY.get(locale, COPY["en"]).get(key, COPY["en"].get(key, key))


def _css() -> None:
    st.markdown(
        """
        <style>
        section[data-testid="stSidebar"]{background:radial-gradient(circle at top left,rgba(37,99,235,.24),transparent 32%),radial-gradient(circle at bottom right,rgba(16,185,129,.18),transparent 34%),linear-gradient(180deg,#0f172a,#111827 48%,#020617);border-right:1px solid rgba(148,163,184,.2)}
        section[data-testid="stSidebar"] *{color:#e5e7eb}
        section[data-testid="stSidebar"] a{border-radius:15px;padding:.24rem .45rem;font-weight:800;border:1px solid transparent;transition:.16s ease}
        section[data-testid="stSidebar"] a:hover{background:rgba(37,99,235,.18);border-color:rgba(96,165,250,.2);transform:translateX(2px)}
        section[data-testid="stSidebar"] .stButton>button{border-radius:15px!important;font-weight:900!important;border:1px solid rgba(148,163,184,.24)!important;background:rgba(15,23,42,.66)!important;color:#f8fafc!important}
        section[data-testid="stSidebar"] div[data-baseweb="select"]>div,
        section[data-testid="stSidebar"] div[data-baseweb="select"] div[role="combobox"],
        section[data-testid="stSidebar"] .react-aria-ComboBox>div[role="group"]{background:#111827!important;border:1px solid rgba(148,163,184,.34)!important;border-radius:15px!important;color:#f8fafc!important;opacity:1!important}
        section[data-testid="stSidebar"] div[data-baseweb="select"] span,
        section[data-testid="stSidebar"] div[data-baseweb="select"] input,
        section[data-testid="stSidebar"] div[data-baseweb="select"] div[role="combobox"],
        section[data-testid="stSidebar"] .react-aria-ComboBox input[role="combobox"]{background:transparent!important;color:#f8fafc!important;-webkit-text-fill-color:#f8fafc!important;caret-color:#f8fafc!important;opacity:1!important}
        section[data-testid="stSidebar"] .react-aria-ComboBox input[role="combobox"]::placeholder{color:#94a3b8!important;-webkit-text-fill-color:#94a3b8!important;opacity:1!important}
        section[data-testid="stSidebar"] div[data-baseweb="select"] svg,
        section[data-testid="stSidebar"] .react-aria-ComboBox button[aria-label="Open"],
        section[data-testid="stSidebar"] .react-aria-ComboBox button[aria-label="Open"] svg{background:transparent!important;border:0!important;box-shadow:none!important;fill:#cbd5e1!important;color:#cbd5e1!important;opacity:1!important}
        section[data-testid="stSidebar"] div[data-baseweb="select"]>div:hover,
        section[data-testid="stSidebar"] .react-aria-ComboBox>div[role="group"]:hover{border-color:rgba(96,165,250,.58)!important}
        section[data-testid="stSidebar"] div[data-baseweb="select"]>div:focus-within,
        section[data-testid="stSidebar"] .react-aria-ComboBox>div[role="group"]:focus-within{border-color:#60a5fa!important;box-shadow:0 0 0 3px rgba(96,165,250,.18)!important}
        .tm-side-card{padding:1rem;border-radius:24px;border:1px solid rgba(148,163,184,.22);background:rgba(15,23,42,.72);box-shadow:0 18px 44px rgba(0,0,0,.2);margin:.35rem 0 1rem}
        .tm-side-brand{background:radial-gradient(circle at top left,rgba(37,99,235,.28),transparent 42%),radial-gradient(circle at bottom right,rgba(16,185,129,.18),transparent 44%),rgba(15,23,42,.88)}
        .tm-side-row{display:flex;align-items:center;gap:.78rem}.tm-side-logo{width:54px;height:54px;border-radius:19px;display:flex;align-items:center;justify-content:center;font-size:1.75rem;background:linear-gradient(135deg,#2563eb,#10b981)}
        .tm-side-title{font-size:1.27rem;font-weight:950;color:#f8fafc!important}.tm-side-muted{color:#94a3b8!important;font-size:.8rem;line-height:1.42}
        .tm-side-avatar{width:58px;height:58px;border-radius:21px;background:linear-gradient(135deg,#60a5fa,#34d399);display:flex;align-items:center;justify-content:center;font-weight:950}
        .tm-side-kicker{color:#93c5fd!important;font-size:.7rem;font-weight:950;text-transform:uppercase;letter-spacing:.08em}.tm-side-name{font-weight:950;color:#f8fafc!important}
        .tm-side-section{color:#94a3b8!important;font-size:.7rem;font-weight:950;letter-spacing:.115em;text-transform:uppercase;margin:1.05rem 0 .4rem}
        .tm-side-health{display:flex;justify-content:space-between;padding:.18rem 0;font-size:.76rem}.tm-side-dot{display:inline-block;width:.55rem;height:.55rem;border-radius:50%;background:#22c55e;margin-right:.35rem;box-shadow:0 0 0 4px rgba(34,197,94,.12)}
        .tm-owner{margin-top:.65rem;padding:.7rem;border-radius:15px;border:1px solid rgba(251,191,36,.28);background:rgba(251,191,36,.07);color:#fde68a!important;font-size:.7rem;font-weight:850}
        </style>
        """,
        unsafe_allow_html=True,
    )


def _section(title: str) -> None:
    st.markdown(
        f'<div class="tm-side-section" dir="auto">{safe_html(title)}</div>',
        unsafe_allow_html=True,
    )


def _brand() -> None:
    st.markdown(
        '<div class="tm-side-card tm-side-brand"><div class="tm-side-row">'
        '<div class="tm-side-logo">🎯</div><div>'
        '<div class="tm-side-title">TalentMatch Pro™</div>'
        f'<div class="tm-side-muted" dir="auto">{safe_html(c("tagline"))}</div>'
        '</div></div></div>',
        unsafe_allow_html=True,
    )


def _profile_sync_label() -> str:
    """Show only the last verified sync time, never the current clock time."""
    state = get_profile_state()
    if state not in {"verified", "stale"}:
        return "—"

    raw_timestamp = st.session_state.get("profile_last_verified_at")
    if raw_timestamp is None:
        return "—"

    try:
        # Streamlit session state is dynamically typed; stringify the value
        # before conversion so Pylance does not treat ``None``/``Any`` as a
        # possible argument to ``float``.
        timestamp = float(str(raw_timestamp))
    except (TypeError, ValueError):
        return "—"

    return datetime.fromtimestamp(timestamp, timezone.utc).strftime("%H:%M UTC")


def _user() -> None:
    logged = is_logged_in()
    reconnecting = not logged and is_session_recovery_pending()
    if logged:
        name = get_display_name()
    elif reconnecting:
        name = c("waking")
    else:
        name = c("guest")
    initials = get_initials(name) if logged else "TM"
    entitlement = (
        get_entitlement_state(load_if_missing=False)
        if logged
        else "signed_out"
    )

    if reconnecting:
        membership = c("profile_syncing")
        plan = c("waking").upper()
    elif not logged:
        membership = c("create")
        plan = c("signin").upper()
    elif entitlement == "pro":
        membership = c("premium")
        plan = "PRO"
    elif entitlement == "free":
        membership = c("starter")
        plan = "FREE"
    else:
        membership = c("profile_syncing")
        plan = "SYNC"

    sync = _profile_sync_label() if logged else "—"

    st.markdown(
        '<div class="tm-side-card"><div class="tm-side-row">'
        f'<div class="tm-side-avatar">{safe_html(initials)}</div><div>'
        f'<div class="tm-side-kicker" dir="auto">{safe_html(c("welcome"))}</div>'
        f'<div class="tm-side-name" dir="auto">{safe_html(name)}</div>'
        f'<div class="tm-side-muted" dir="auto">{safe_html(membership)}</div>'
        '</div></div>'
        f'<div class="tm-side-muted" style="margin-top:.7rem" dir="auto">'
        f'{safe_html(plan)} • {safe_html(c("sync"))}: {safe_html(sync)}</div>'
        '</div>',
        unsafe_allow_html=True,
    )


def _sync_theme_selection() -> None:
    """Synchronize the widget theme before the next full Streamlit rerun."""
    selected = str(st.session_state.get("tm_sidebar_theme", "system")).strip().lower()
    st.session_state[THEME_KEY] = selected if selected in THEMES else "system"


def _preferences() -> None:
    _section(f"🌍 {t('language.title', default='Language')}")
    render_language_selector(compact=True, key="tm_sidebar_language")
    _section(f"🎨 {c('appearance')}")

    current = str(st.session_state.get(THEME_KEY, "system")).strip().lower()
    if current not in THEMES:
        current = "system"

    if "tm_sidebar_theme" not in st.session_state:
        st.session_state["tm_sidebar_theme"] = current

    selected = st.selectbox(
        c("theme"),
        THEMES,
        format_func=lambda value: c(value),
        key="tm_sidebar_theme",
        on_change=_sync_theme_selection,
        label_visibility="collapsed",
    )

    st.session_state[THEME_KEY] = selected
    apply_theme_overrides(selected)


def _nav() -> None:
    pro_access = get_entitlement_state(load_if_missing=False) == "pro"

    _section(c("workspace"))
    st.page_link("app.py", label=f"🏠 {t('navigation.dashboard')}")
    st.page_link("pages/cv_analysis.py", label=f"📄 {t('navigation.cv_analysis')}")
    st.page_link("pages/ats_checker.py", label=f"📋 {t('navigation.ats_checker')}")
    st.page_link("pages/cv_rewrite.py", label=f"✍ {t('navigation.cv_rewrite')}")

    _section(c("pro_tools"))
    target = "pages/semantic_match.py" if pro_access else "pages/pricing.py"
    lock = "" if pro_access else " 🔒"
    st.page_link(target, label=f"🧠 {t('navigation.semantic_match')}{lock}")

    _section(c("recruiter"))
    recruiter_target = "pages/recruiter_mode.py" if pro_access else "pages/pricing.py"
    database_target = "pages/candidate_database.py" if pro_access else "pages/pricing.py"
    st.page_link(recruiter_target, label=f"👥 {t('navigation.recruiter_mode')}{lock}")
    st.page_link(database_target, label=f"🗂 {t('navigation.candidate_database')}{lock}")

    _section(c("account"))
    st.page_link("pages/history.py", label=f"📜 {t('navigation.history')}")
    st.page_link("pages/pricing.py", label=f"💳 {t('navigation.pricing')}")
    st.page_link("pages/account.py", label=f"⚙ {t('navigation.account')}")

    if is_admin_user(load_if_missing=False):
        _section(c("administration"))
        st.page_link(
            "pages/admin_analytics.py",
            label=f"📊 {c('admin_analytics')}",
        )
        st.page_link("pages/bank_test.py", label="🏦 Bank Test")

    _section(c("company"))
    st.page_link("pages/about.py", label=f"ℹ {t('navigation.about')}")
    st.page_link("pages/contact.py", label=f"📬 {t('navigation.contact')}")
    st.page_link("pages/terms.py", label=f"📃 {t('navigation.terms')}")
    st.page_link("pages/privacy.py", label=f"🔒 {t('navigation.privacy')}")
    st.page_link("pages/refund.py", label=f"💸 {t('navigation.refund')}")


def _quick_actions() -> None:
    pro_access = get_entitlement_state(load_if_missing=False) == "pro"
    _section(f"⚡ {c('quick')}")
    left, right = st.columns(2)

    with left:
        st.page_link(
            "pages/cv_analysis.py",
            label=f"📄 {c('analyze')}",
            use_container_width=True,
        )
        st.page_link(
            "pages/cv_rewrite.py",
            label=f"✍ {c('rewrite')}",
            use_container_width=True,
        )

    with right:
        st.page_link(
            "pages/ats_checker.py",
            label=f"📋 {c('ats')}",
            use_container_width=True,
        )
        target = "pages/recruiter_mode.py" if pro_access else "pages/pricing.py"
        st.page_link(
            target,
            label=f"👥 {t('navigation.recruiter_mode')}",
            use_container_width=True,
        )


def _auth() -> None:
    st.divider()

    if is_logged_in():
        if st.button(f"🔄 {c('refresh')}", use_container_width=True):
            refresh_profile(force=True)
            st.rerun()

        if st.button(f"🚪 {t('navigation.logout')}", use_container_width=True):
            logout_and_redirect()
    elif is_session_recovery_pending():
        if st.button(f"🔄 {c('refresh')}", use_container_width=True):
            st.session_state.pop("persistent_session_restore_last_attempt_at", None)
            st.session_state.pop("session_recovery_started_at", None)
            st.rerun()
    else:
        st.page_link("pages/login.py", label=f"🔐 {t('navigation.login')}")
        st.page_link("pages/register.py", label=f"📝 {t('navigation.register')}")


@st.fragment(run_every="15s")
def _retry_session_restore() -> None:
    """Retry only while a valid browser cookie is awaiting API recovery."""
    st.empty()
    if not is_session_recovery_pending():
        return

    now = time.time()
    try:
        started_at = float(st.session_state.get("session_recovery_started_at") or now)
        last_attempt_at = float(
            st.session_state.get("persistent_session_restore_last_attempt_at") or 0
        )
    except (TypeError, ValueError):
        return

    if now - started_at >= AUTOMATIC_RECOVERY_WINDOW_SECONDS:
        return
    if now - last_attempt_at < 10:
        return

    if restore_auth():
        st.session_state.pop("session_recovery_started_at", None)
        st.rerun()


def _render_browser_api_wake() -> None:
    """Make the same public readiness request that recovers an idle API tab.

    This runs in the visitor's browser without credentials or session data.
    Streamlit's server-side recovery fragment then restores the HttpOnly session.
    """
    if not is_session_recovery_pending():
        st.session_state.pop("session_recovery_started_at", None)
        return

    now = time.time()
    try:
        started_at = float(st.session_state.get("session_recovery_started_at") or now)
    except (TypeError, ValueError):
        started_at = now
    st.session_state["session_recovery_started_at"] = started_at
    if now - started_at >= AUTOMATIC_RECOVERY_WINDOW_SECONDS:
        return

    components.html(
        f"""
        <script>
        (() => {{
            const endpoint = {json.dumps(PUBLIC_API_WAKE_URL)};
            const deadline = Date.now() + 360000;
            const pause = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
            const wake = async () => {{
                while (Date.now() < deadline) {{
                    const controller = new AbortController();
                    const timer = setTimeout(() => controller.abort(), 80000);
                    try {{
                        await fetch(endpoint, {{
                            method: "GET",
                            mode: "no-cors",
                            credentials: "omit",
                            cache: "no-store",
                            signal: controller.signal
                        }});
                    }} catch (_error) {{
                        // The server-side retry determines whether auth recovered.
                    }} finally {{
                        clearTimeout(timer);
                    }}
                    await pause(12000);
                }}
            }};
            wake();
        }})();
        </script>
        """,
        width=1,
        height=1,
        scrolling=False,
    )
    _retry_session_restore()


def _readiness_circuit(
    readiness: dict[str, object],
    service_name: str,
    *,
    live_label: bool = False,
) -> tuple[str, str]:
    circuits = readiness.get("external_service_circuits")
    if not isinstance(circuits, dict):
        return c("unknown"), "🟡"

    service = circuits.get(service_name)
    if not isinstance(service, dict):
        return c("unknown"), "🟡"

    state = str(service.get("state") or "").strip().lower()
    if state == "closed":
        return (c("live") if live_label else c("ready")), "🟢"
    if state == "open":
        return "Unavailable", "🔴"
    return "Recovering", "🟡"


def _health_and_footer() -> None:
    readiness = get_cached_backend_readiness()
    if not isinstance(readiness, dict):
        unknown = (c("sync"), "🟡")
        backend = database = firebase = paypal = openai = unknown
    else:
        readiness_status = str(readiness.get("status") or "").strip().lower()
        backend = (
            (c("ready"), "🟢")
            if readiness_status == "ready"
            else ("Not ready", "🟡")
            if readiness_status
            else (c("unknown"), "🟡")
        )
        database_value = readiness.get("database_connection_ok")
        database = (
            ("Connected", "🟢")
            if database_value is True
            else ("Unavailable", "🔴")
            if database_value is False
            else (c("unknown"), "🟡")
        )
        firebase = _readiness_circuit(readiness, "firebase_authentication")
        paypal = _readiness_circuit(readiness, "paypal", live_label=True)
        openai = _readiness_circuit(readiness, "openai")

    statuses = (backend, database, firebase, paypal, openai)
    healthy = all(icon == "🟢" for _, icon in statuses)

    def row(label: str, status: tuple[str, str]) -> str:
        value, icon = status
        return (
            f'<div class="tm-side-health"><span>{icon} {safe_html(label)}</span>'
            f'<span>{safe_html(value)}</span></div>'
        )

    st.markdown(
        '<div class="tm-side-card">'
        f'<div class="tm-side-title" style="font-size:.9rem" dir="auto">'
        f'{"🟢" if healthy else "🟡"} {safe_html(c("health"))}</div>'
        f'{row("Backend", backend)}'
        f'{row("Frontend", (c("ready"), "🟢"))}'
        f'{row("Firebase", firebase)}'
        f'{row("PayPal", paypal)}'
        f'{row("OpenAI", openai)}'
        '</div>'
        '<div class="tm-side-card tm-side-muted">'
        f'<b style="color:#f8fafc">TalentMatch Pro™ {APP_VERSION}</b><br>'
        f'<span dir="auto">{safe_html(c("original"))}</span><br>'
        'PayPal • OpenAI • PDF • Recruiter Workspace'
        f'<div class="tm-owner" dir="auto">{safe_html(c("owner"))}<br>'
        '<b>Dejan Jović</b><br>TMP-V3-FINAL-2026</div>'
        '</div>',
        unsafe_allow_html=True,
    )


def render_sidebar() -> None:
    """Render the TalentMatch Pro v3 enterprise sidebar."""
    with st.sidebar:
        _css()
        _brand()
        _user()
        _preferences()
        _quick_actions()
        _nav()
        _auth()
        _health_and_footer()
        _render_browser_api_wake()
