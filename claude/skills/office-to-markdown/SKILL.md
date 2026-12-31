---
name: office-to-markdown
description: Convert Word, PowerPoint and Excel files (.docx, .pptx, .xlsx) to Markdown before reading them. Use whenever you need the content of one of these files, including several at once or from a shell command. Not for PDF, which Read opens directly, and not for creating or editing Office files.
---

# Office to Markdown

Convert first, then read the copy:

```bash
python3 -I ~/Developer/dotfiles/claude/hooks/office_to_markdown.py FILE...
```

It prints one line per file with the path of its Markdown copy. Open that path with Read. For a long copy, search it first and read only the part you need.

If you call Read on the Office file itself, a hook runs the same conversion and gives you the path, so there is no need to run it again.

## When a file gives no text

The command exits 1 and says which file and why. Never report that file as empty or guess what it holds.

- **Holds no text:** the content is probably in images. Extract them to the scratchpad (`unzip FILE 'word/media/*' 'ppt/media/*' -d DIR`) and open them with Read.
- **Not converted:** the message gives the reason. A password-protected or damaged file needs the user.

## When to go back to the original

The copy is for reading only. Use the original file for:

- **Any edit.** Never rebuild an Office file from its Markdown copy.
- **Excel formulas.** The copy holds the last calculated values, and `NaN` where a cell is empty or was never calculated.
- **Images, charts, layout and formatting.** The copy leaves them out or marks only their place.
- **Tracked changes and comments in Word.** Check the original when they matter.
