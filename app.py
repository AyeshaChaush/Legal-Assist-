"""
Legal Assist+ : Streamlit UI (v4: authentication, encrypted storage, login lockout, admin
security dashboard, tamper-evident audit log, integrity certificates, prompt-injection guard)
------------------------------------------------
Connects directly to your existing backend logic (analyze_document.py and
query_legal_assist.py). This version adds: persistent chat history (saved to
disk, survives restarts), a proper always-accessible Login tab, a professional
theme, and a defensive safety net against stray HTML in LLM output.

BEFORE RUNNING:
    pip install streamlit

Run with:
    streamlit run app.py

IMPORTANT: also place the included config.toml file at:
    .streamlit/config.toml
(create the .streamlit folder in your project root if it doesn't exist)
This sets the color theme -- without it, the app still works, just with
default Streamlit styling instead of the intended navy/blue theme.
"""

import io
import re
import json
import html
import time
from datetime import datetime
from pathlib import Path

import streamlit as st

import security_utils as su
import prompt_guard as pg
import ots_anchor as oa
import security_showcase as showcase

from analyze_document import (
    extract_text_from_pdf,
    split_into_clauses,
    embed_clauses,
    retrieve_clauses,
    retrieve_law,
    build_combined_prompt,
    ask_llm,
    review_clause_batch,
    check_missing_clauses,
    CLAUSE_BATCH_SIZE,
    load_everything,
)
from query_legal_assist import (
    retrieve as retrieve_general_law,
    build_prompt as build_general_prompt,
)
from translation_utils import (
    SUPPORTED_LANGUAGES,
    translate_to_english,
    translate_from_english,
)

# ---------------------------------------------------------
# PAGE CONFIG
# ---------------------------------------------------------
st.set_page_config(page_title="Legal Assist+", page_icon="⚖️", layout="wide")


@st.cache_resource
def security_bootstrap():
    """Runs once per server start: create tables, check keys, purge old uploads."""
    su.init_db()
    su._master_key()
    su._jwt_secret()
    su.run_integrity_checks(cli=True)   # writes 'integrity_failure' to the audit log if a chain or anchor is broken
    return su.purge_expired()


try:
    security_bootstrap()
except RuntimeError as e:
    st.error(f"Security setup problem: {e}")
    st.stop()

su.purge_if_due()   # removes expired uploads at most once an hour, even on a long-running server

RISK_COLORS = {
    "High": "#c0392b",
    "Medium": "#d97e2c",
    "Medium-High": "#c96a1f",
    "Low": "#b58e1f",
    "None": "#2e7d4f",
}

NO_SOURCES_MESSAGE = (
    "I couldn't find relevant sections in my legal sources for that question. "
    "Try naming the Act or the specific topic, for example: 'What offences does the "
    "Information Technology Act 2000 cover?'"
)

CUSTOM_CSS = """
<style>
    .stApp { background-color: #ffffff; }
    section[data-testid="stSidebar"] {
        background-color: #10233b;
    }
    section[data-testid="stSidebar"] * { color: #e8edf2 !important; }
    section[data-testid="stSidebar"] button {
        background-color: #1a3a5c !important;
        border: 1px solid #2c5580 !important;
        border-radius: 6px;
    }
    section[data-testid="stSidebar"] button:hover {
        background-color: #2c5580 !important;
    }
    h1, h2, h3 { color: #10233b; }
    .stChatMessage { border-radius: 10px; }
    div[data-testid="stExpander"] {
        border: 1px solid #dbe2ea;
        border-radius: 8px;
    }
    .stButton>button[kind="primary"] {
        background-color: #1a3a5c;
        border: none;
    }
    .stButton>button[kind="primary"]:hover {
        background-color: #2c5580;
    }
    /* sidebar dropdowns: dark-blue box with white text, matching the sidebar (the pale text on a white box was unreadable) */
    section[data-testid="stSidebar"] [data-baseweb="select"],
    section[data-testid="stSidebar"] [data-baseweb="select"] div { background-color: #1a3a5c !important; }
    section[data-testid="stSidebar"] [data-baseweb="select"] > div {
        border: 1px solid #4a78ab !important; border-radius: 8px !important; }
    section[data-testid="stSidebar"] [data-baseweb="select"] * {
        color: #ffffff !important; -webkit-text-fill-color: #ffffff !important; opacity: 1 !important; }
    section[data-testid="stSidebar"] [data-baseweb="select"] svg { fill: #ffffff !important; color: #ffffff !important; }
    /* a finished product, not a developer preview: no Deploy button, no Streamlit footer */
    .stAppDeployButton, [data-testid="stAppDeployButton"], .stDeployButton { display: none !important; }
    footer { visibility: hidden; }
    /* page banner shared by every page */
    .hero { background: linear-gradient(135deg, #0b2a55 0%, #1f5fbf 100%); border-radius: 14px;
            padding: 22px 28px; margin: 0 0 18px 0; }
    .hero h1 { color: #ffffff !important; margin: 0 0 6px 0 !important; padding: 0 !important; font-size: 2rem !important; }
    .hero p { color: #dbe7ff !important; margin: 0 !important; font-size: 1.02rem; }
    .hero .hero-badges span { display: inline-block; background: rgba(255,255,255,.16);
            border: 1px solid rgba(255,255,255,.35); color: #ffffff; border-radius: 999px;
            padding: 3px 12px; margin: 12px 8px 0 0; font-size: .82rem; }
    div[data-testid="stVerticalBlockBorderWrapper"] { border-radius: 12px; }
</style>
"""


# ---------------------------------------------------------
# PERSISTENT CHAT STORAGE (survives app restarts, unlike session_state alone)
# ---------------------------------------------------------
def load_chat_history():
    """Per-user, encrypted. Guests get an empty in-memory history."""
    user = st.session_state.get("user")
    if user:
        return su.load_user_chat(user["id"])
    return {"qa_history": [], "doc_qa_history": {}}


def save_chat_history():
    """Persist only for logged-in users. Guest chats live in memory only."""
    user = st.session_state.get("user")
    if not user:
        return
    su.save_user_chat(user["id"], {
        "qa_history": st.session_state.qa_history,
        "doc_qa_history": st.session_state.doc_qa_history_by_doc,
    })


def clean_answer_text(text):
    """
    Defensive safety net: strips stray HTML tags the LLM might emit despite
    instructions not to, and converts <br> into real markdown line breaks
    so nothing shows up as literal '<br>' text in the UI.
    """
    if not text:
        return text
    text = pg.strip_active_content(text)   # an image link in model output would make the browser call another server
    text = re.sub(r"<br\s*/?>", "\n\n", text, flags=re.IGNORECASE)
    text = re.sub(r"<[^>]+>", "", text)  # strip any other stray HTML tags
    return html.unescape(text)


def format_source_line(s):
    """Formats one retrieved source for display -- statute citation vs case judgment."""
    if s.get("chunk_type") == "judgment":
        return f"- **{s['act_name']}** *(Court Judgment)* -- {s['title']}"
    return f"- **{s['act_name']}**, Section {s['number']}: {s['title']}"


# ---------------------------------------------------------
# CACHED RESOURCE LOADING (runs once, not on every interaction)
# ---------------------------------------------------------
@st.cache_resource(show_spinner="Loading Legal Assist+ knowledge base...")
def get_resources():
    return load_everything()


law_index, law_chunks, embed_model, groq_client = get_resources()

# ---------------------------------------------------------
# SESSION STATE INIT
# ---------------------------------------------------------
if "initialized" not in st.session_state:
    saved = load_chat_history()
    st.session_state.qa_history = saved["qa_history"]
    st.session_state.doc_qa_history_by_doc = saved["doc_qa_history"]
    st.session_state.initialized = True

if "page" not in st.session_state:
    st.session_state.page = "welcome"
if "doc_clauses" not in st.session_state:
    st.session_state.doc_clauses = None
if "doc_embeddings" not in st.session_state:
    st.session_state.doc_embeddings = None
if "doc_name" not in st.session_state:
    st.session_state.doc_name = None
if "doc_review_done" not in st.session_state:
    st.session_state.doc_review_done = False
if "doc_review_results" not in st.session_state:
    st.session_state.doc_review_results = []
if "doc_missing_report" not in st.session_state:
    st.session_state.doc_missing_report = ""
if "user" not in st.session_state:
    st.session_state.user = None
if "token" not in st.session_state:
    st.session_state.token = None
if "doc_id" not in st.session_state:
    st.session_state.doc_id = None
if "last_upload_sig" not in st.session_state:
    st.session_state.last_upload_sig = None
if "rejected_sig" not in st.session_state:
    st.session_state.rejected_sig = None
if "doc_injection_flags" not in st.session_state:
    st.session_state.doc_injection_flags = []
if "cert" not in st.session_state:
    st.session_state.cert = None


def go_to(page_name):
    st.session_state.page = page_name


def page_hero(title, subtitle, badges=()):
    """Blue banner at the top of a page. All text is escaped."""
    chips = "".join("<span>" + html.escape(b) + "</span>" for b in badges)
    st.markdown(
        "<div class='hero'><h1>" + html.escape(title) + "</h1><p>" + html.escape(subtitle) + "</p>"
        "<div class='hero-badges'>" + chips + "</div></div>",
        unsafe_allow_html=True,
    )


def current_doc_qa_history():
    """Follow-up Q&A history, scoped per document name, persisted to disk."""
    if not st.session_state.doc_name:
        return []
    return st.session_state.doc_qa_history_by_doc.get(st.session_state.doc_name, [])


def reset_doc_state():
    st.session_state.doc_clauses = None
    st.session_state.doc_embeddings = None
    st.session_state.doc_name = None
    st.session_state.doc_review_done = False
    st.session_state.doc_review_results = []
    st.session_state.doc_missing_report = ""
    st.session_state.doc_id = None
    st.session_state.doc_injection_flags = []


def start_session(user):
    """Called after a successful login: issue a JWT and load this user's chats."""
    st.session_state.user = user
    st.session_state.token = su.create_token(user)
    saved = load_chat_history()
    st.session_state.qa_history = saved["qa_history"]
    st.session_state.doc_qa_history_by_doc = saved["doc_qa_history"]
    reset_doc_state()
    st.session_state.last_upload_sig = None
    st.session_state.rejected_sig = None
    st.session_state.cert = None


def end_session():
    """Logout / expiry / deletion: wipe everything user-specific from memory."""
    st.session_state.user = None
    st.session_state.token = None
    st.session_state.qa_history = []
    st.session_state.doc_qa_history_by_doc = {}
    reset_doc_state()
    st.session_state.last_upload_sig = None
    st.session_state.rejected_sig = None
    st.session_state.cert = None
    st.session_state.page = "welcome"


# Enforce JWT validity (8-hour expiry) on every interaction.
if st.session_state.token and not su.verify_token(st.session_state.token):
    su.audit("session_expired", st.session_state.user)
    end_session()

st.markdown(CUSTOM_CSS, unsafe_allow_html=True)

# ---------------------------------------------------------
# SIDEBAR (persistent navigation -- always includes Login/Account)
# ---------------------------------------------------------
with st.sidebar:
    st.markdown("## ⚖️ Legal Assist+")
    st.caption("AI-powered legal information & document review for Indian law")
    st.divider()

    st.button("Home", use_container_width=True, on_click=go_to, args=("home",))
    st.button("Ask a Legal Question", use_container_width=True, on_click=go_to, args=("qa",))
    st.button("Analyze My Document", use_container_width=True, on_click=go_to, args=("doc",))
    st.button("Security & Blockchain Lab", use_container_width=True, on_click=go_to, args=("lab",))

    st.divider()
    st.markdown("**Jurisdiction**")
    # radio buttons sit directly on the dark sidebar, so the text is always readable
    jurisdiction = st.radio(
        "Filter by state (optional)",
        ["All India (Central law only)", "Maharashtra"],
        label_visibility="collapsed",
        key="jurisdiction_select",
    )
    st.caption(
        "Central law always applies. Selecting a state also includes that "
        "state's specific laws. Currently only Maharashtra is available in "
        "our dataset -- more states coming soon."
    )

    st.divider()
    st.markdown("**Language**")
    st.radio(
        "Choose your language",
        list(SUPPORTED_LANGUAGES.keys()),
        label_visibility="collapsed",
        key="language_select",
    )
    st.caption(
        "Ask and receive answers in your chosen language. Retrieval and "
        "legal reasoning always happen in English internally, then the "
        "question and answer are translated at the edges."
    )

    st.divider()
    user = st.session_state.user
    if user:
        st.success(f"Signed in as **{user['email']}**")
        if su.is_admin(user["id"]):
            st.button("Security dashboard", use_container_width=True, on_click=go_to, args=("security",))
        if st.button("Log Out", use_container_width=True):
            su.audit("logout", user)
            end_session()
            st.rerun()
        with st.expander("Privacy & my data"):
            st.caption(
                "Uploaded documents are encrypted (AES-256) and automatically "
                f"deleted after {su.DEFAULT_RETENTION_DAYS} days. Your chat history is "
                "stored encrypted and visible only to you. Security events (logins, uploads) "
                "are kept in a tamper-evident log that never contains your document text or file names."
            )
            confirm = st.checkbox(
                "Permanently delete my account, documents and chats",
                key="confirm_delete",
            )
            if st.button("Delete my account and data", disabled=not confirm, use_container_width=True):
                su.delete_all_user_data(user["id"])
                end_session()
                st.rerun()
    else:
        st.caption("Guest mode: nothing is saved between sessions.")
        st.button("Log In / Sign Up", use_container_width=True, on_click=go_to, args=("welcome",))

    if st.session_state.doc_name:
        st.info(f"Document loaded:\n**{st.session_state.doc_name}**")

    with st.expander("About this project"):
        st.write(
            "Legal Assist+ answers legal questions and reviews your documents using "
            "Retrieval-Augmented Generation, grounded strictly in verified Indian legal "
            "sources (BNS, BNSS, BSA, Constitution, and more) -- with citations, not "
            "guesses."
        )

    st.divider()
    st.caption(
        "This tool provides legal *information*, not legal *advice*. "
        "Consult a qualified lawyer for decisions with serious consequences."
    )


# ---------------------------------------------------------
# PAGE: WELCOME / LOGIN
# ---------------------------------------------------------
CONSENT_TEXT = (
    "I consent to Legal Assist+ processing the questions and documents I submit in order "
    "to provide this service. I understand that text from them is sent to a third-party "
    "AI provider (Groq) to generate answers, that uploaded documents are stored encrypted "
    f"and auto-deleted after {su.DEFAULT_RETENTION_DAYS} days, and that I can delete all my "
    "data at any time (Digital Personal Data Protection Act, 2023)."
)


def render_welcome():
    st.markdown("<br>", unsafe_allow_html=True)
    col1, col2, col3 = st.columns([1, 2, 1])
    with col2:
        st.markdown("# ⚖️ Legal Assist+")
        st.markdown("##### Making Indian law accessible, one question at a time")
        st.caption("🔒 AES-256-GCM encryption · scrypt passwords · hash-chained audit log · Bitcoin-anchored integrity")
        st.markdown("<br>", unsafe_allow_html=True)

        if st.session_state.user:
            st.success(f"You are signed in as {st.session_state.user['email']}.")
            st.button("Go to Home ->", type="primary", on_click=go_to, args=("home",))
            return

        with st.container(border=True):
            tab_login, tab_signup = st.tabs(["Log In", "Sign Up"])

            with tab_login:
                with st.form("login_form"):
                    email = st.text_input("Email", placeholder="you@example.com")
                    password = st.text_input("Password", type="password")
                    submitted = st.form_submit_button("Log In", use_container_width=True)
                if submitted:
                    user, login_msg = su.login(email, password)   # includes the lockout after repeated failures
                    if user:
                        start_session(user)
                        go_to("home")
                        st.rerun()
                    else:
                        st.error(login_msg)

            with tab_signup:
                with st.form("signup_form"):
                    s_email = st.text_input("Email", placeholder="you@example.com", key="su_email")
                    s_pw = st.text_input(
                        f"Password (min {su.MIN_PASSWORD_LEN} characters)", type="password", key="su_pw"
                    )
                    s_pw2 = st.text_input("Confirm password", type="password", key="su_pw2")
                    consent = st.checkbox(CONSENT_TEXT, key="su_consent")
                    submitted = st.form_submit_button("Create Account", use_container_width=True)
                if submitted:
                    if s_pw != s_pw2:
                        st.error("Passwords do not match.")
                    else:
                        ok, msg = su.register_user(s_email, s_pw, consent)
                        (st.success if ok else st.error)(msg)

            st.divider()
            if st.button("Continue as Guest ->", use_container_width=True, type="primary"):
                go_to("home")
                st.rerun()
            st.caption(
                "Guests can use every feature, but nothing is saved: chats and "
                "documents disappear when you close the tab."
            )


# ---------------------------------------------------------
# PAGE: HOME / DASHBOARD
# ---------------------------------------------------------
def render_home():
    page_hero(
        "Welcome to Legal Assist+",
        "An AI legal assistant grounded in verified Indian law -- the Constitution, "
        "BNS, BNSS, BSA, and other Central and State Acts -- built to explain legal "
        "information clearly and review your own documents for risks.",
        ["Cited answers", "Contract review", "Encrypted vault", "Bitcoin-anchored"],
    )

    col1, col2 = st.columns(2)
    with col1:
        with st.container(border=True):
            st.markdown("### Ask a Legal Question")
            st.write(
                "Get clear, direct answers to questions about Indian law -- grounded "
                "strictly in real statutes, never guessed."
            )
            st.button("Start Asking ->", key="home_qa_btn", on_click=go_to, args=("qa",))

    with col2:
        with st.container(border=True):
            st.markdown("### Analyze My Document")
            st.write(
                "Upload your own contract or agreement. Legal Assist+ scans every "
                "clause, flags risks, and checks what protections might be missing."
            )
            st.button("Upload a Document ->", key="home_doc_btn", on_click=go_to, args=("doc",))

    st.markdown("<br>", unsafe_allow_html=True)
    with st.container(border=True):
        st.markdown("### 🔒 Security & Blockchain Lab")
        st.write(
            "See exactly how your documents are protected: AES-256-GCM encryption, scrypt password hashing, "
            "tamper-evident hash chains and a timestamp on the Bitcoin blockchain. Try to tamper with the chain "
            "yourself, then verify our proof against the real Bitcoin network."
        )
        st.button("Open the Lab ->", key="home_lab_btn", on_click=go_to, args=("lab",))

    st.markdown("#### Everything you can do")
    features = [
        ("📚 Grounded answers", "Every answer cites the Act and section it came from, plus sampled court judgments."),
        ("📝 Clause-by-clause risk review", "Each clause of your contract is rated None, Low, Medium or High, with plain-language reasons."),
        ("🧩 Missing-clause check", "Finds protections a well-drafted agreement should have but yours does not."),
        ("💬 Follow-up questions", "Ask about your own document and the general law together."),
        ("📍 State law filter", "Add Maharashtra law (Rent Control, Land Revenue) on top of Central law."),
        ("🕰️ Knows repealed sections", "Says plainly when a section was repealed and finds the right Act when you name one."),
        ("🔐 Encrypted vault", "Saved documents are AES-256 encrypted, auto-deleted after 7 days, and erasable any time."),
        ("📜 Integrity certificates", "Download proof that your document was not changed since upload, verifiable later."),
        ("🛡️ Hostile-document warning", "Hidden instructions inside an uploaded file are detected and flagged."),
    ]
    for row_start in range(0, len(features), 3):
        for col, (title, text) in zip(st.columns(3), features[row_start:row_start + 3]):
            with col:
                with st.container(border=True):
                    st.markdown("**" + title + "**")
                    st.caption(text)

    st.markdown("<br>", unsafe_allow_html=True)
    st.info(
        "**Disclaimer:** Legal Assist+ provides legal information to help you "
        "understand your situation -- it does not replace professional legal advice."
    )


# ---------------------------------------------------------
# PAGE: LEGAL Q&A
# ---------------------------------------------------------
def render_qa():
    page_hero(
        "Ask a Legal Question",
        "Answers are grounded only in verified Indian legal sources, with citations.",
        ["Cited sources", "Refuses to guess", "English / Hindi / Marathi"],
    )

    for entry in st.session_state.qa_history:
        with st.chat_message("user"):
            st.write(entry["question"])
        with st.chat_message("assistant"):
            st.markdown(clean_answer_text(entry["answer"]))
            if entry["sources"]:
                with st.expander(f"Sources ({len(entry['sources'])})"):
                    for s in entry["sources"]:
                        st.markdown(format_source_line(s))

    question = st.chat_input("Ask about Indian law...")
    if question:
        with st.chat_message("user"):
            st.write(question)
        with st.chat_message("assistant"):
            lang_code = SUPPORTED_LANGUAGES[st.session_state.language_select]
            retrieved = []
            try:
                with st.spinner("Searching legal sources and generating an answer..."):
                    # Translate the question to English before it enters the pipeline.
                    # Retrieval and the LLM always operate in English internally.
                    question_en = translate_to_english(question, lang_code, groq_client)

                    jur = "Central" if st.session_state.jurisdiction_select.startswith("All India") else st.session_state.jurisdiction_select  # FIXED: was None, which skipped filtering entirely instead of restricting to Central-only
                    retrieved = retrieve_general_law(question_en, law_index, law_chunks, embed_model, jurisdiction_filter=jur)
                    if retrieved:
                        prompt = build_general_prompt(question_en, retrieved)
                        raw_answer = ask_llm(prompt, groq_client, max_tokens=2500)
                        answer_en = clean_answer_text(raw_answer)
                    else:
                        answer_en = NO_SOURCES_MESSAGE

                    # Translate the finished English answer into the user's chosen language.
                    answer = translate_from_english(answer_en, lang_code, groq_client)
                st.markdown(answer)
                if retrieved:
                    with st.expander(f"Sources ({len(retrieved)})"):
                        for s in retrieved:
                            st.markdown(format_source_line(s))
            except RuntimeError as e:
                answer = f"⚠️ {e}"
                st.error(answer)

        st.session_state.qa_history.append(
            {"question": question, "answer": answer, "sources": retrieved}
        )
        save_chat_history()


# ---------------------------------------------------------
# PAGE: DOCUMENT ANALYSIS
# ---------------------------------------------------------
def parse_risk_counts(review_texts):
    counts = {"High": 0, "Medium": 0, "Medium-High": 0, "Low": 0, "None": 0}
    for text in review_texts:
        for level in counts:
            counts[level] += len(re.findall(rf"Risk:\s*\*?\*?{level}\b", text))
    return counts


def open_saved_document(doc_id):
    """Decrypts a saved PDF, rebuilds its clauses, and restores any saved review."""
    user = st.session_state.user
    try:
        data = su.load_document(user["id"], doc_id)
    except Exception as e:
        st.error(f"Could not open this document: {e}")
        return False

    name = next((d["original_name"] for d in su.list_documents(user["id"]) if d["id"] == doc_id), "document.pdf")
    try:
        with st.spinner("Opening your saved document..."):
            raw_text = extract_text_from_pdf(io.BytesIO(data))
            clauses = split_into_clauses(raw_text)
            clause_embeddings = embed_clauses(clauses, embed_model)
    except Exception:
        st.error("This saved document could not be read as a PDF.")
        return False

    reset_doc_state()
    st.session_state.doc_name = name
    st.session_state.doc_id = doc_id
    st.session_state.doc_clauses = clauses
    st.session_state.doc_embeddings = clause_embeddings
    st.session_state.doc_injection_flags = pg.scan_injection(raw_text)

    review = su.load_review(user["id"], doc_id)
    if review:
        st.session_state.doc_review_results = review.get("results", [])
        st.session_state.doc_missing_report = review.get("missing", "")
        st.session_state.doc_review_done = True
    return True


def render_saved_documents():
    user = st.session_state.user
    if not user:
        return
    docs = su.list_documents(user["id"])
    if not docs:
        return
    by_id = {d["id"]: d for d in docs}

    def label(doc_id):
        d = by_id[doc_id]
        age_days = int((time.time() - d["uploaded_at"]) / 86400)
        left = max(0, su.DEFAULT_RETENTION_DAYS - age_days)
        when = datetime.fromtimestamp(d["uploaded_at"]).strftime("%d %b %Y")
        return f"{d['original_name']}  |  uploaded {when}  |  {left} day(s) left"

    with st.expander(f"My saved documents ({len(docs)})", expanded=not st.session_state.doc_clauses):
        chosen = st.selectbox("Choose a document", list(by_id), format_func=label, key="saved_doc_select")
        c1, c2 = st.columns(2)
        if c1.button("Open", use_container_width=True, key="open_saved_btn"):
            if open_saved_document(chosen):
                st.rerun()
        if c2.button("Delete", use_container_width=True, key="delete_saved_btn"):
            name = by_id[chosen]["original_name"]
            su.delete_document(user["id"], chosen)
            st.session_state.doc_qa_history_by_doc.pop(name, None)
            save_chat_history()
            if st.session_state.doc_id == chosen:
                reset_doc_state()
            st.rerun()
        st.caption(
            "Saved documents and their reviews are encrypted and removed automatically "
            f"after {su.DEFAULT_RETENTION_DAYS} days."
        )
        render_certificate_tools(user, chosen)


def render_certificate_tools(user, doc_id):
    """Integrity certificate for the chosen document, and a verifier for certificates issued earlier."""
    st.markdown("**Integrity certificate**")
    st.caption(
        "Proves your stored file is unchanged since you uploaded it. It records the file's SHA-256 "
        "fingerprint in a tamper-evident hash chain (a ledger, not a public blockchain). The document "
        "text itself is never part of the certificate."
    )
    if st.button("Create integrity certificate", use_container_width=True, key="cert_btn"):
        try:
            st.session_state.cert = su.integrity_certificate(user["id"], doc_id)
            su.audit("certificate_issued", user, f"doc={doc_id}")
        except Exception as e:
            st.session_state.cert = None
            st.error(f"Could not create the certificate: {e}")

    cert = st.session_state.cert
    if cert and cert.get("doc_id") == doc_id:
        (st.success if cert["file_intact"] else st.error)(
            "Stored file is unchanged since upload." if cert["file_intact"]
            else "The stored file does NOT match its original fingerprint."
        )
        (st.success if cert["ledger_entry_ok"] else st.error)(
            "Fingerprint is recorded in the ledger." if cert["ledger_entry_ok"]
            else "Fingerprint is not correctly recorded in the ledger."
        )
        (st.success if cert["chain_ok"] else st.error)(
            "Ledger chain is intact." if cert["chain_ok"] else "The ledger chain is broken."
        )
        if cert["anchored_by"]:
            st.info(f"Covered by {len(cert['anchored_by'])} signed anchor(s).")
        else:
            st.caption("Not covered by an admin anchor yet. The certificate is still valid.")
        st.download_button(
            "Download certificate (JSON)",
            data=json.dumps(cert, indent=2),
            file_name=f"integrity_certificate_{doc_id[:8]}.json",
            mime="application/json",
            key="cert_download",
        )

    with st.expander("Verify a certificate"):
        cert_file = st.file_uploader("Certificate file (.json)", type=["json"], key="verify_cert_file")
        pdf_copy = st.file_uploader("Your own copy of the PDF (optional)", type=["pdf"], key="verify_pdf_copy")
        if cert_file:
            try:
                loaded = json.loads(cert_file.getvalue().decode("utf-8"))
                if not isinstance(loaded, dict):
                    raise ValueError("not a certificate")
                ok, problems = su.verify_certificate(loaded)
            except Exception:
                st.error("This does not look like a Legal Assist+ certificate.")
            else:
                if ok:
                    st.success("Certificate is genuine and the ledger still contains the recorded entry.")
                else:
                    st.error("Certificate check failed: " + "; ".join(problems))
                if pdf_copy:
                    if su.file_matches_certificate(loaded, pdf_copy.getvalue()):
                        st.success("Your PDF has exactly the fingerprint written on the certificate.")
                    else:
                        st.error("Your PDF does NOT match the fingerprint on the certificate.")


def render_injection_warning():
    flags = st.session_state.doc_injection_flags
    if not flags:
        return
    st.warning(
        "**This document contains text that looks like instructions to an AI reviewer.** "
        "Legal Assist+ treats everything inside your document as data and ignores such "
        "instructions, but a clause that tries to steer an automated review is itself worth "
        "a close look. The review below is not affected."
    )
    with st.expander(f"What was found ({len(flags)})"):
        for f in flags:
            st.text(f"- {f['label']}: {f['snippet']}")


def render_doc():
    page_hero(
        "Analyze My Document",
        "Upload a contract or agreement. Legal Assist+ reviews it clause by clause.",
        ["Clause-by-clause risk", "Missing-clause check", "AES-256 encrypted"],
    )

    if st.session_state.user:
        st.caption(
            "Your upload is encrypted (AES-256) and auto-deleted after "
            f"{su.DEFAULT_RETENTION_DAYS} days."
        )
    else:
        st.caption("Guest mode: your document is processed in memory and never saved.")

    render_saved_documents()

    uploaded_file = st.file_uploader("Upload a PDF document", type=["pdf"])

    upload_sig = (uploaded_file.name, uploaded_file.size) if uploaded_file else None
    if uploaded_file and upload_sig != st.session_state.last_upload_sig:
        file_bytes = uploaded_file.getvalue()
        ok, problem = su.validate_upload(uploaded_file.name, file_bytes)   # size, type and PDF header
        if not ok:
            st.error(problem)
            if st.session_state.rejected_sig != upload_sig:
                st.session_state.rejected_sig = upload_sig
                su.audit("upload_rejected", st.session_state.user, problem)
        else:
            new_doc_id = None
            can_continue = True
            if st.session_state.user:
                try:
                    new_doc_id = su.store_document(st.session_state.user["id"], uploaded_file.name, file_bytes)
                except ValueError as e:      # too large, or the per-user document limit
                    st.error(str(e))
                    can_continue = False
            if can_continue:
                st.session_state.last_upload_sig = upload_sig
                uploaded_file.seek(0)
                try:
                    with st.spinner("Extracting and splitting your document into clauses..."):
                        raw_text = extract_text_from_pdf(uploaded_file)
                        clauses = split_into_clauses(raw_text)
                        if not clauses:
                            raise ValueError("no text found")
                        clause_embeddings = embed_clauses(clauses, embed_model)
                except Exception:
                    st.error(
                        "We could not read any text from this PDF. It may be damaged, password-protected, "
                        "or a scan made of images."
                    )
                    su.audit("upload_unreadable", st.session_state.user)
                    if new_doc_id:
                        su.delete_document(st.session_state.user["id"], new_doc_id)
                else:
                    flags = pg.scan_injection(raw_text)
                    if flags:
                        su.audit("injection_flagged", st.session_state.user,
                                 f"{len(flags)} pattern(s)" + (f" doc={new_doc_id}" if new_doc_id else ""))
                    st.session_state.doc_name = uploaded_file.name
                    st.session_state.doc_id = new_doc_id
                    st.session_state.doc_clauses = clauses
                    st.session_state.doc_embeddings = clause_embeddings
                    st.session_state.doc_injection_flags = flags
                    st.session_state.doc_review_done = False
                    st.session_state.doc_review_results = []
                    st.session_state.doc_missing_report = ""
                    st.success(f"Found {len(clauses)} clauses in your document.")

    render_injection_warning()

    if st.session_state.doc_clauses and not st.session_state.doc_review_done:
        if st.button("Run Full Review", type="primary"):
            clauses = st.session_state.doc_clauses
            progress = st.progress(0, text="Starting review...")
            results = []
            total_batches = (len(clauses) + CLAUSE_BATCH_SIZE - 1) // CLAUSE_BATCH_SIZE

            for i in range(0, len(clauses), CLAUSE_BATCH_SIZE):
                batch = clauses[i:i + CLAUSE_BATCH_SIZE]
                batch_num = i // CLAUSE_BATCH_SIZE + 1
                progress.progress(
                    batch_num / (total_batches + 1),
                    text=f"Reviewing clauses {batch[0]['clause_number']}-{batch[-1]['clause_number']}...",
                )
                findings = review_clause_batch(batch, law_index, law_chunks, embed_model, groq_client)
                results.append(clean_answer_text(findings))

            progress.progress(1.0, text="Checking for missing standard protections...")
            missing_report = clean_answer_text(check_missing_clauses(clauses, groq_client))

            st.session_state.doc_review_results = results
            st.session_state.doc_missing_report = missing_report
            st.session_state.doc_review_done = True
            if st.session_state.user and st.session_state.doc_id:
                su.save_review(
                    st.session_state.user["id"], st.session_state.doc_id,
                    {"results": results, "missing": missing_report},
                )
            progress.empty()
            st.rerun()

    if st.session_state.doc_review_done:
        results = st.session_state.doc_review_results
        counts = parse_risk_counts(results)

        st.markdown("### Review Summary")
        cols = st.columns(5)
        for col, (level, count) in zip(cols, counts.items()):
            with col:
                st.markdown(
                    f"<div style='text-align:center; padding:10px; border-radius:8px; "
                    f"background-color:{RISK_COLORS[level]}22; border:1px solid {RISK_COLORS[level]}'>"
                    f"<span style='font-size:28px; font-weight:bold; color:{RISK_COLORS[level]}'>{count}</span><br>"
                    f"<span style='font-size:13px;'>{level} Risk</span></div>",
                    unsafe_allow_html=True,
                )

        st.markdown("<br>", unsafe_allow_html=True)
        st.markdown("### Clause-by-Clause Review")
        for i, findings in enumerate(results):
            with st.expander(f"Clause batch {i + 1}", expanded=(i == 0)):
                st.markdown(findings)

        st.markdown("### Missing Standard Protections")
        with st.container(border=True):
            st.markdown(st.session_state.doc_missing_report)

        st.info(
            "This is an automated risk scan to help you understand your document. "
            "It does not replace professional legal advice, especially for anything "
            "with significant financial or legal consequences."
        )

        st.markdown("---")
        st.markdown("### Ask About Your Document")

        for entry in current_doc_qa_history():
            with st.chat_message("user"):
                st.write(entry["question"])
            with st.chat_message("assistant"):
                st.markdown(clean_answer_text(entry["answer"]))

        doc_question = st.chat_input("Ask a question about your uploaded document...")
        if doc_question:
            with st.chat_message("user"):
                st.write(doc_question)
            with st.chat_message("assistant"):
                lang_code = SUPPORTED_LANGUAGES[st.session_state.language_select]
                translation_failed = False
                try:
                    with st.spinner("Checking your document and relevant law..."):
                        doc_question_en = translate_to_english(doc_question, lang_code, groq_client)

                        retrieved_clauses = retrieve_clauses(
                            doc_question_en, st.session_state.doc_clauses,
                            st.session_state.doc_embeddings, embed_model
                        )
                        jur = "Central" if st.session_state.jurisdiction_select.startswith("All India") else st.session_state.jurisdiction_select  # FIXED: was None, which skipped filtering entirely instead of restricting to Central-only
                        retrieved_law_results = retrieve_law(doc_question_en, law_index, law_chunks, embed_model, jurisdiction_filter=jur)
                        prompt = build_combined_prompt(doc_question_en, retrieved_clauses, retrieved_law_results)
                        raw_answer = ask_llm(prompt, groq_client, max_tokens=2048)
                        answer_en = clean_answer_text(raw_answer)

                        answer = translate_from_english(answer_en, lang_code, groq_client)
                    st.markdown(answer)
                except RuntimeError as e:
                    translation_failed = True
                    answer = f"⚠️ {e}"
                    st.error(answer)

            if not translation_failed:
                doc_name = st.session_state.doc_name
                if doc_name not in st.session_state.doc_qa_history_by_doc:
                    st.session_state.doc_qa_history_by_doc[doc_name] = []
                st.session_state.doc_qa_history_by_doc[doc_name].append(
                    {"question": doc_question, "answer": answer}
                )
                save_chat_history()

    elif not st.session_state.doc_clauses:
        st.info("Upload a PDF above to get started.")


# ---------------------------------------------------------
# PAGE: SECURITY DASHBOARD (admin only; every call below is checked again inside security_utils)
# ---------------------------------------------------------
def fmt_time(ts):
    return datetime.fromtimestamp(ts).strftime("%d %b %Y %H:%M:%S")


def render_security():
    page_hero(
        "Security dashboard",
        "Audit log, locked accounts and Bitcoin-anchored integrity.",
        ["Admin only", "Hash-chained audit log"],
    )
    user = st.session_state.user
    if not user or not su.is_admin(user["id"]):
        st.error("Admin access required.")
        return
    try:
        ov = su.admin_overview(user)
    except PermissionError:
        st.error("Admin access required.")
        return

    cols = st.columns(4)
    cols[0].metric("Accounts", ov["users"])
    cols[1].metric("Saved documents", ov["documents"])
    cols[2].metric("Locked accounts", ov["locked_accounts"])
    cols[3].metric("Injection warnings", ov["injection_flags"])

    tab_audit, tab_locked, tab_integrity = st.tabs(["Audit log", "Locked accounts", "Integrity and anchors"])

    with tab_audit:
        limit = st.selectbox("Show the latest", [50, 100, 250, 500], key="audit_limit")
        rows = su.read_audit(user, limit)
        st.dataframe(
            [{"#": r["seq"], "When": fmt_time(r["ts"]), "Who": r["who"], "Event": r["event"], "Details": r["detail"]}
             for r in rows],
            use_container_width=True, hide_index=True,
        )
        st.caption(
            "Hash-chained: editing or deleting an entry breaks the chain. The log never stores passwords, "
            "file names or document text. Failed logins are recorded under a keyed pseudonym, not the e-mail."
        )

    with tab_locked:
        locked = su.list_locked(user)
        if not locked:
            st.info("No account is locked right now.")
        for item in locked:
            minutes = max(1, -(-item["seconds_left"] // 60))
            if item["email"]:
                c1, c2 = st.columns([3, 1])
                c1.write(f"{item['email']}  (locked for about {minutes} more minute(s))")
                if c2.button("Unlock", key=f"unlock_{item['who']}"):
                    su.unlock_account(user, item["email"])
                    st.rerun()
            else:
                st.write(f"Unknown address (pseudonym {item['who']}), locked for about {minutes} more minute(s).")
        st.caption(f"{su.MAX_FAILED_LOGINS} wrong passwords lock an address for {su.LOCKOUT_SECONDS // 60} minutes.")

    with tab_integrity:
        st.write(
            "Every uploaded document's SHA-256 fingerprint is chained into a ledger, and every security event "
            "into the audit log. An **anchor** is a signed snapshot of both chain heads. Anything recorded "
            "before an anchor cannot be rewritten without the anchor check failing. The anchor's fingerprint "
            "can then be **timestamped on the Bitcoin blockchain** (OpenTimestamps): a public network that "
            "nobody here controls, so even the owner of this computer cannot backdate or rewrite it."
        )
        b1, b2, b3 = st.columns(3)
        if b1.button("Run integrity checks", use_container_width=True, key="run_checks"):
            res = su.run_integrity_checks(user)
            (st.success if res["ledger_ok"] else st.error)(
                "Document ledger: OK" if res["ledger_ok"] else f"Document ledger BROKEN at entry #{res['ledger_bad_seq']}"
            )
            (st.success if res["audit_ok"] else st.error)(
                "Audit log: OK" if res["audit_ok"] else f"Audit log BROKEN at entry #{res['audit_bad_seq']}"
            )
            for a in res["anchors"]:
                (st.success if a["status"] == "ok" else st.error)(f"Anchor {a['file']}: {a['status']}")
            if not res["anchors"]:
                st.info("No anchors yet. Create one.")
        if b2.button("Create anchor now", use_container_width=True, key="make_anchor", type="primary"):
            try:
                a = su.create_anchor(user)
                st.success(f"Anchor written to data/anchors/{a['file']}")
                st.code(f"ledger head (entry #{a['ledger_seq']}): {a['ledger_head']}\n"
                        f"audit head  (entry #{a['audit_seq']}): {a['audit_head']}", language=None)
            except ValueError as e:
                st.error(str(e))
        if b3.button("Timestamp newest anchor on Bitcoin", use_container_width=True, key="stamp_ots"):
            try:
                with st.spinner("Contacting the OpenTimestamps calendar servers..."):
                    res = oa.stamp_newest_anchor(user)
                if res["ok"]:
                    st.success(f"Timestamp requested for {res['anchor']} (proof: {res['ots_file']}). "
                               "It is pending until the Bitcoin transaction is confirmed, usually within 12 hours.")
                elif res.get("already"):
                    st.info(res["message"])
                else:
                    st.error(res["message"] + " Check the internet connection and try again.")
                    for cal, err in res["errors"].items():
                        st.caption(f"{cal}: {err}")
            except ValueError as e:
                st.error(str(e))

        anchors = su.list_anchors()
        if anchors:
            st.markdown("**Anchors on this server**")
            st.dataframe(
                [{"File": a["file"], "Created": fmt_time(a["created_at"]) if a.get("created_at") else "?",
                  "Ledger entry": a.get("ledger_seq"), "Audit entry": a.get("audit_seq"),
                  "Bitcoin timestamp": oa.proof_status(su.ANCHOR_DIR / a["file"])["text"]} for a in anchors],
                use_container_width=True, hide_index=True,
            )
            newest = anchors[-1]
            if not newest.get("unreadable"):
                st.download_button(
                    "Download newest anchor", data=json.dumps(newest, indent=2), file_name=newest["file"],
                    mime="application/json", key="anchor_download",
                )
                ots_file = su.ANCHOR_DIR / (newest["file"] + ".ots")
                if ots_file.exists():
                    st.download_button(
                        "Download newest Bitcoin timestamp proof (.ots)", data=ots_file.read_bytes(),
                        file_name=ots_file.name, mime="application/octet-stream", key="ots_download",
                    )
        st.caption(
            "How it fits together: the ledger and audit log are private hash chains kept here; the Bitcoin "
            "timestamp is the public blockchain layer that proves an anchor existed at a given time and was "
            "never changed. Only a 32-byte hash is sent, never a document. After about 12 hours upgrade the "
            ".ots file with the OpenTimestamps client and verify it at opentimestamps.org (drop the anchor "
            ".json and the .ots file there). Also keep a copy of data/anchors outside this computer, for "
            "example in GitHub."
        )


# ---------------------------------------------------------
# ROUTER
# ---------------------------------------------------------
if st.session_state.page == "welcome":
    render_welcome()
elif st.session_state.page == "home":
    render_home()
elif st.session_state.page == "qa":
    render_qa()
elif st.session_state.page == "doc":
    render_doc()
elif st.session_state.page == "security":
    render_security()
elif st.session_state.page == "lab":
    showcase.render_showcase(
        st, go_to=go_to,
        is_admin=bool(st.session_state.user and su.is_admin(st.session_state.user["id"])),
    )
