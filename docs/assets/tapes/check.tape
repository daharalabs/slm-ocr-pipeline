# `just check`, the local gate, run from the repository root:
#   vhs docs/assets/tapes/check.tape   (or `just readme-gifs`)
# Needs Docker running and the layout model fetched, so that no test is skipped.
# `just check` is `check-python` then `check-rust`; the tape runs the two halves
# the other way round, so that the last screen shows the Python summary.
# Played back ten times faster than it ran.

Output docs/assets/terminal/check.gif

Require just
Require uv
Require cargo

Set Shell "bash"
Set FontSize 14
Set Width 1000
Set Height 560
Set Padding 22
Set Theme "GitHub Dark"
Set WindowBar Colorful
Set BorderRadius 10
Set Framerate 8
Set TypingSpeed 60ms
Set PlaybackSpeed 10

# A plain prompt, no warning about a stray virtual environment, and pytest's
# header (which prints the checkout's absolute path) left out.
Hide
Type "export PS1='$ ' BASH_SILENCE_DEPRECATION_WARNING=1 PYTEST_ADDOPTS=--no-header ORT_DISABLE_TELEMETRY=1; unset VIRTUAL_ENV; clear"
Enter
Sleep 1s
Show

Type "just check-rust && just check-python"
Sleep 1s
Enter
Wait+Line@1500s /^\$\s*$/
Sleep 50s
