"""Shared pieces of the Streamlit pages: current database, model status and chart styling."""

from __future__ import annotations

import os
from pathlib import Path

import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
import streamlit as st

from . import db, demo, forecast
from .config import Settings, load_settings
from .llm import OllamaClient
from .parsing import escape_markdown as safe_markdown
from .parsing import rupees  # noqa: F401  (used by the pages as ui.rupees)

# Colour-blind-safe order. Outlet 1 is always blue and Outlet 2 always orange.
SERIES = ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17"]
INK, MUTED, GRID = "#2b2320", "#666666", "#e8e4e0"


def current() -> tuple[Settings, Path]:
    """Settings and a ready-to-use database path."""
    settings = load_settings()
    if settings.demo_mode:
        demo.ensure_demo(settings.db_path)
    db.init_db(settings.db_path)
    return settings, settings.db_path


def version(path: Path) -> int:
    """Changes whenever the database file changes, so cached results never go stale."""
    return os.stat(path).st_mtime_ns


@st.cache_data(ttl=10, show_spinner=False)
def _model_problem(model: str, url: str) -> str | None:
    return OllamaClient(Settings(model=model, ollama_url=url)).problem()


def model_problem(settings: Settings) -> str | None:
    return _model_problem(settings.model, settings.ollama_url)


def ready_client(settings: Settings) -> OllamaClient | None:
    return None if model_problem(settings) else OllamaClient(settings)


def show_model_problem(problem: str, effect: str) -> None:
    st.warning(f"**The AI model is not available.** {problem}\n\n{effect}", icon=":material/power_off:")
    if st.button("Check again", icon=":material/refresh:"):
        _model_problem.clear()
        st.rerun()


def sidebar_status(settings: Settings) -> None:
    with st.sidebar:
        if settings.demo_mode:
            st.info("**Demo data.** All figures are invented. Switch to your own data in Settings.", icon=":material/science:")
        else:
            st.success("**Your data**", icon=":material/storefront:")
        if problem := model_problem(settings):
            st.caption(f":material/power_off: AI model off. {problem}")
        else:
            st.caption(f":material/check_circle: AI model ready: {settings.model}")


def no_sales_message() -> None:
    st.info("No sales have been imported yet. Import a POS export to see this page, or switch on demo mode in Settings.",
            icon=":material/upload_file:")
    st.page_link("views/import_data.py", label="Go to Import data", icon=":material/upload_file:")


def percent(value: float | None) -> str:
    return "–" if value is None or pd.isna(value) else f"{value:.0%}"


def outlet_colors(outlets: list[str]) -> dict[str, str]:
    return dict(zip(outlets, SERIES))


def _style(fig: go.Figure, height: int, money: bool, value_axis: str) -> go.Figure:
    fig.update_layout(
        height=height, margin=dict(l=8, r=16, t=8, b=8), paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)",
        font=dict(color=INK, size=13), bargap=0.35, bargroupgap=0.08, hoverlabel=dict(bgcolor="white", font_color=INK),
        legend=dict(orientation="h", y=1.02, yanchor="bottom", x=0, title_text=""))
    fig.update_xaxes(title_text="", gridcolor=GRID, linecolor=GRID, tickfont_color=MUTED, showgrid=value_axis == "x")
    fig.update_yaxes(title_text="", gridcolor=GRID, linecolor=GRID, tickfont_color=MUTED, showgrid=value_axis == "y")
    if money:
        fig.update_layout({f"{value_axis}axis": dict(tickprefix="₹", tickformat=",.0f")})
    return fig


def line_chart(data: pd.DataFrame, x: str, y: str, color: str | None = None, colors: dict | None = None,
               money: bool = False, height: int = 320) -> go.Figure:
    data = data.sort_values(x)
    fig = px.line(data, x=x, y=y, color=color, color_discrete_map=colors or {}, color_discrete_sequence=SERIES, markers=len(data) <= 40)
    fig.update_traces(line_width=2, marker_size=7, hovertemplate="%{y:,.0f}" if money else "%{y:,.2~f}")
    fig.update_layout(hovermode="x unified")
    fig = _style(fig, height, money, "y")
    return fig.update_yaxes(rangemode="tozero")


def bar_chart(data: pd.DataFrame, label: str, value: str | list[str], color: str | None = None, colors: dict | None = None,
              money: bool = False, horizontal: bool = True, height: int | None = None) -> go.Figure:
    """Horizontal bars suit item names; vertical bars suit ordered labels such as hours and weeks."""
    axes = dict(x=value, y=label, orientation="h") if horizontal else dict(x=label, y=value)
    fig = px.bar(data, **axes, color=color, barmode="group", color_discrete_map=colors or {}, color_discrete_sequence=SERIES)
    axis = "x" if horizontal else "y"
    fig.update_traces(marker_cornerradius=4, hovertemplate=("%{y}: %{x:,.2~f}" if horizontal else "%{x}: %{y:,.2~f}") + "<extra>%{fullData.name}</extra>")
    if not color and isinstance(value, str):
        fig.update_traces(hovertemplate="%{y}: %{x:,.2~f}<extra></extra>" if horizontal else "%{x}: %{y:,.2~f}<extra></extra>")
    groups = data[label].nunique()
    fig = _style(fig, height or (max(200, 60 + 34 * groups) if horizontal else 320), money, axis)
    if horizontal:
        fig.update_yaxes(autorange="reversed", type="category")
    return fig


def show_chart(fig: go.Figure, key: str) -> None:
    st.plotly_chart(fig, width="stretch", key=key, config={"displayModeBar": False})


@st.cache_data(show_spinner="Checking past accuracy...", max_entries=20)
def cached_forecast(path: str, data_version: int, outlet: str, horizon: int):
    """History and backtest take a second or two, so they are kept until the data changes."""
    history = forecast.load_history(path, outlet)
    return None if history is None else (history, forecast.backtest(history, horizon))
