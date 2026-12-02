"""The language name lives here and nowhere else in the code.

To rename the language: change NAME below and rename the `scrty/` package
directory. Everything else (CLI text, file extensions, home folder, env var)
is derived from these constants.
"""

NAME = "scrty"
VERSION = "0.1.0"
SCRIPT_EXT = "." + NAME            # script files, e.g. job.scrty
CONTAINER_EXT = ".box"             # one sandbox == one container file
HOME_DIR = "." + NAME              # default folder (in the current dir) that holds sandboxes
HOME_ENV = NAME.upper() + "_HOME"  # host environment variable that overrides the folder
