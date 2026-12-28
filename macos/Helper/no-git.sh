#!/bin/sh
# Stands in for git on a Mac without Apple's developer tools. See
# buildRunEngineScript in TrampolineInstaller.swift.
echo "git is not installed on this Mac. Install Apple's developer tools to use it." >&2
exit 127
