# `slm-ocr parse` end to end against the engine simulator, from the repository
# root: vhs docs/assets/tapes/parse.tape (or `just readme-gifs`). Needs Docker,
# the layout model (`just fetch-models`) and the `parse` command of task 3.7.
# The simulator echoes what it is sent, so the text it returns is not a
# transcription; the tape shows the shape of the output, not its quality.

Output docs/assets/terminal/parse.gif

Require docker
Require uv
Require jq

Set Shell "bash"
Set FontSize 15
Set Width 1100
Set Height 560
Set Padding 22
Set Theme "GitHub Dark"
Set WindowBar Colorful
Set BorderRadius 10
Set Framerate 12
Set TypingSpeed 28ms

Hide
Type "export PS1='$ ' BASH_SILENCE_DEPRECATION_WARNING=1 ORT_DISABLE_TELEMETRY=1; unset VIRTUAL_ENV"
Enter
Type "docker compose up --detach --wait > /dev/null 2>&1; clear"
Enter
Wait+Line@120s /^\$\s*$/
Show

Type "uv run slm-ocr parse contracts/examples/documents/two-page-text.pdf \"
Enter
Type "  --engine-url http://127.0.0.1:18000 --model test/recogniser --profile glm-ocr \"
Enter
Type "  --output result.json --markdown result.md"
Sleep 600ms
Enter
Wait+Line@120s /^\$\s*$/
Type "echo exit code $?"
Enter
Sleep 1s
Type `jq '{pages: (.pages | length), elements: (.elements | length), types: ([.elements[].type] | unique), failed: ([.elements[] | select(.status == "failed")] | length)}' result.json`
Sleep 600ms
Enter
Sleep 6s

Hide
Type "rm -f result.json result.md; docker compose down"
Enter
Sleep 8s
