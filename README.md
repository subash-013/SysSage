# SysSage

A Linux troubleshooting assistant that helps you understand what went wrong, when it happened, and what your system is doing now.

## Project Description

Movie playback from my server stopped, and its shared files became inaccessible. Rebooting restored access but did not explain the failure. I built SysSage to bring metrics, process activity, kernel messages, and service events into one timeline: "What happened before access failed?"

Historical questions use recorded time windows; current-state questions use restricted live probes. SysSage helps investigate causes, not automatically repair the machine. It cannot reconstruct periods the collector never recorded.

**Individual project:** I developed and integrated the collector, evidence/query backend, chat UI, configuration/deployment tooling, and tests using the open-source components listed below.
