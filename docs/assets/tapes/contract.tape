# The contract suite against the in-memory implementation, from the repository
# root: vhs docs/assets/tapes/contract.tape (or `just readme-gifs`).
# Any target's base URL can take the place of http://127.0.0.1:18010.

Output docs/assets/terminal/contract.gif

Require just
Require uv
Require lsof

Set Shell "bash"
Set FontSize 15
Set Width 1100
Set Height 330
Set Padding 22
Set Theme "GitHub Dark"
Set WindowBar Colorful
Set BorderRadius 10
Set Framerate 12
Set TypingSpeed 45ms

# Start the in-memory implementation in the background, slowed down as CI runs
# it, so that the suite sees a job before it finishes.
Hide
Type "export PS1='$ ' BASH_SILENCE_DEPRECATION_WARNING=1 PYTEST_ADDOPTS=--no-header; unset VIRTUAL_ENV"
Enter
Type "just serve-memory --delay-before-running 1 --delay-before-end 1 > /dev/null 2>&1 &"
Enter
Sleep 5s
Type "clear"
Enter
Show

Type "just contract http://127.0.0.1:18010 --poll-interval 0.2 --require-unfinished"
Sleep 800ms
Enter
Wait+Line@120s /^\$\s*$/
Sleep 5s

Hide
Type "kill $(lsof -tiTCP:18010 -sTCP:LISTEN)"
Enter
Sleep 1s
