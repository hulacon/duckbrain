"""Page 6: Guide — orientation for a new user.

This is the old app landing page. Top nav made a dedicated welcome screen a
detour on every launch, so the content moved here and the default landing is
computed instead (Pipeline with a project open, Setup without — see ``app.py``).

The "New to Talapas?" signpost lives here too, merged in from its own page —
one orientation page, and the best lever on nav length (its label was the
bar's longest). The newcomer content itself stays in
``docs/new-to-talapas.md``, and that is deliberate: the people
who need it most are exactly the people who cannot launch this GUI yet, so the
canonical copy has to be readable on GitHub before any setup. This page only
points, so it never drifts.
"""

import streamlit as st

st.set_page_config(page_title="Guide — duckbrain", layout="wide")
st.title("duckbrain")

st.markdown(
    """
    A general-purpose neuroimaging toolbox for LCNI/Talapas HPC users at UO —
    raw DICOMs → BIDS → preprocessing → QC, without writing pipeline scripts.

    ## Where to work

    The switch at the top left goes between the two views of a project:

    - **Pipeline** — home, once a project is open. A map of what this project
      runs, in order, and how far along it is. Click a step to run it or export
      its job scripts, change its settings, or see its folders and the exact
      command. Drag optional steps in or out.
      A script of your lab's can be a step too: see `docs/project-steps.md`.
    - **Status** — every subject and session, one row each: what is done,
      running, failed or left. Open a job's log, cancel it, and read warnings
      about the project.

    Three parts of the work have a page of their own, opened from the map:

    - **Scanner files** and **dcm2bids** — import scans, then check each series
      and convert to BIDS.
    - **BIDS dataset** — `participants.tsv` and `dataset_description.json`, BIDS
      validation, and what every session should contain.
    - **Your review** — look at each run's quality and decide whether to keep it.

    ## First time here?

    Choose **Projects** at the top right, then **Open or create a project**, and
    point duckbrain at a project directory — it is the anchor everything else is
    derived from (`sourcedata/`, `derivatives/`, `code/`). Projects you open are
    remembered there, so you can get back to them without browsing.

    `QUICKSTART.md` in the repo covers install, container builds, and the layered
    config in more detail.

    ## New to Talapas, the command line, or GitHub altogether?

    If words like *compute node*, *SLURM*, or *PIRG* are new to you, there is a
    guide for exactly that. It lives in the repository rather than in this GUI,
    so it can be read **before** any setup — by the people who can't launch
    this page yet:

    ### :material/menu_book: [New to Talapas? — the newcomer guide](https://github.com/hulacon/duckbrain/blob/main/docs/new-to-talapas.md)

    It covers, in plain words:

    - **The five-minute picture** — what a cluster, a compute node, SLURM,
      and a PIRG are, and what duckbrain does with them.
    - **The canonical tutorials** — the command line, Talapas/RACS,
      Git/GitHub, conda, SLURM, and the neuroimaging side (BIDS, fMRIPrep,
      MRIQC).
    - **Check with your PI first** — the setup steps that encode a *lab*
      decision (PIRG and SLURM account, the shared conda environment, the
      containers, tool versions, NORDIC, where projects live) and so should
      be asked about, not defaulted.
    - **What you do *not* need to learn** — duckbrain writes, submits, and
      monitors your SLURM jobs for you.

    The checkout serving this GUI carries the same file at
    `docs/new-to-talapas.md`, so it is also readable straight from the clone.
    """
)
