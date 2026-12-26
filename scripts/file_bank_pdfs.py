# /// script
# requires-python = ">=3.12"
# dependencies = ["colorama", "prompt_toolkit", "pick"]
# ///

import os
import filecmp
import sys
import pathlib
import argparse
import subprocess
import tomllib
from datetime import datetime, timedelta
from dataclasses import dataclass
from colorama import Fore, Back, Style, init
from prompt_toolkit import prompt
from pick import pick

init(autoreset=True)

CONFIG_FILENAME = "doctypes.toml"
DEST_ENV_VAR = "FILE_BANK_PDFS_DEST"


def decrypt_pdf(file_path, password):
    result = subprocess.run(
        [
            "qpdf",
            "--decrypt",
            "--replace-input",
            f"--password={password}",
            str(file_path),
        ],
        check=False,
    )

    if result.returncode == 0:
        print(f"{Fore.GREEN}✓ Decrypted: {Style.BRIGHT}{file_path.name}")
    else:
        print(
            f"{Fore.RED}Error decrypting: {Style.BRIGHT}{file_path.name} (Return code: {result.returncode})"
        )


def open_pdf(file_path):
    result = subprocess.run(["open", str(file_path)], check=False)

    if result.returncode == 0:
        print(f"{Fore.GREEN}✓ Opened: {Style.BRIGHT}{file_path.name}")
    else:
        print(
            f"{Fore.RED}Error opening: {Style.BRIGHT}{file_path.name} (Return code: {result.returncode})"
        )


def get_target_name(name_postfix: str | None = None) -> str:
    today = datetime.now()
    first_of_current_month = today.replace(day=1)
    last_month_date = (first_of_current_month - timedelta(days=1)).replace(day=1)
    if name_postfix is None:
        return f"{last_month_date.strftime('%Y-%m')}.pdf"
    return f"{last_month_date.strftime('%Y-%m')} {name_postfix}.pdf"


@dataclass
class DocumentType:
    name: str
    suffix: str


def resolve_destination(args) -> pathlib.Path:
    """Get the destination folder from --dest, falling back to the env var."""
    raw_destination = args.dest or os.environ.get(DEST_ENV_VAR)
    if not raw_destination:
        print(
            f"{Fore.RED}Error: Destination not set. Pass {Fore.YELLOW}--dest{Fore.RED} or set {Fore.YELLOW}{DEST_ENV_VAR}"
        )
        sys.exit(1)

    destination = pathlib.Path(raw_destination).expanduser()
    if not destination.is_dir():
        print(
            f"{Fore.RED}Error: Destination '{Fore.YELLOW}{destination}{Fore.RED}' is not a directory"
        )
        sys.exit(1)
    return destination


def load_document_types(destination: pathlib.Path) -> list[DocumentType]:
    """Load the document types listed in the destination folder's config file."""
    config_path = destination / CONFIG_FILENAME

    def fail(message: str):
        print(f"{Fore.RED}Error: {message} ({Fore.YELLOW}{config_path}{Fore.RED})")
        sys.exit(1)

    try:
        with open(config_path, "rb") as config_file:
            config = tomllib.load(config_file)
    except FileNotFoundError:
        fail(f"{CONFIG_FILENAME} not found")
    except tomllib.TOMLDecodeError as error:
        fail(f"{CONFIG_FILENAME} is not valid TOML: {error}")

    entries = config.get("document")
    if not isinstance(entries, list) or not entries:
        fail(f"{CONFIG_FILENAME} must contain at least one [[document]] entry")

    doc_types = []
    seen_names = set()
    for index, entry in enumerate(entries, start=1):
        for key in ("name", "suffix"):
            value = entry.get(key)
            if not isinstance(value, str) or not value.strip():
                fail(f"[[document]] entry {index} is missing a non-empty '{key}'")
        if entry["name"] in seen_names:
            fail(f"[[document]] entry {index} has a duplicate name '{entry['name']}'")
        seen_names.add(entry["name"])
        doc_types.append(DocumentType(name=entry["name"], suffix=entry["suffix"]))
    return doc_types


def get_choice_document(file_path, doc_types: list[DocumentType]):
    """Get user's choice of document type using menu picker."""
    title = f"Select document type for {file_path.name} (use arrow keys, press ENTER to confirm):"
    options = [doc_type.name for doc_type in doc_types]

    try:
        selected_name, index = pick(options, title)
        return doc_types[index]
    except KeyboardInterrupt:
        print(f"\n{Fore.RED}Operation cancelled.")
        sys.exit(1)


def get_choice_move_file():
    """Get user's choice to move the file using menu picker."""
    title = "Move file to destination folder?"
    options = ["Yes", "No"]

    try:
        selected, index = pick(options, title, default_index=0)
        return index == 0
    except KeyboardInterrupt:
        print(f"\n{Fore.RED}Operation cancelled.")
        sys.exit(1)


def get_choice_delete_duplicate():
    """Get user's choice to delete a source file that is already filed."""
    title = "Delete the duplicate source file?"
    options = ["Yes", "No"]

    try:
        selected, index = pick(options, title, default_index=0)
        return index == 0
    except KeyboardInterrupt:
        print(f"\n{Fore.RED}Operation cancelled.")
        sys.exit(1)


def move_file(file_path, destination_folder, target_name: str):
    while True:
        destination_path = destination_folder / target_name
        if not destination_path.exists():
            os.rename(file_path, destination_path)
            print(
                f"{Fore.GREEN}✓ Moved: {Style.BRIGHT}{file_path.name} to {destination_path}"
            )
            return

        if filecmp.cmp(file_path, destination_path, shallow=False):
            print(
                f"{Fore.YELLOW}An identical file is already filed: {destination_path}"
            )
            if get_choice_delete_duplicate():
                file_path.unlink()
                print(f"{Fore.GREEN}✓ Deleted: {Style.BRIGHT}{file_path}")
            return

        print(
            f"{Fore.RED}A different file already exists in the destination folder: {destination_path}. Manually specify a different name:"
        )
        new_name = prompt(
            "Enter new file name (without extension) or leave blank to cancel: ",
            default=target_name.removesuffix(".pdf"),
        )
        if not new_name.strip():
            print(f"{Fore.RED}Operation cancelled.")
            return
        target_name = f"{new_name}.pdf"


def parse_arguments():
    """Parse command line arguments."""
    parser = argparse.ArgumentParser(
        description="Process and sort bank statements.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )

    parser.add_argument(
        "file_path", type=str, help="Path to the bank statement file to process"
    )
    parser.add_argument(
        "--dest",
        type=str,
        default=None,
        help=f"Destination folder containing {CONFIG_FILENAME}; falls back to ${DEST_ENV_VAR}",
    )

    return parser.parse_args()


def main():
    # Parse command line arguments
    args = parse_arguments()

    # Convert the file path string to a Path object
    file_path = pathlib.Path(args.file_path)

    # Check if the file exists
    if not file_path.exists():
        print(
            f"{Fore.RED}Error: File '{Fore.YELLOW}{file_path}{Fore.RED}' does not exist"
        )
        sys.exit(1)

    # Resolve the destination and its config before prompting for anything
    destination = resolve_destination(args)
    doc_types = load_document_types(destination)

    print(f"{Fore.BLUE}Processing file: {Fore.WHITE}{Style.BRIGHT}{file_path}")

    # Get user's choice of document type using menu picker
    selected_doc_type = get_choice_document(file_path, doc_types)

    print(
        f"\n{Fore.BLUE}Selected document type: {Fore.WHITE}{Style.BRIGHT}{selected_doc_type.name}"
    )

    open_pdf(file_path)

    if get_choice_move_file():
        # Move the decrypted file to the specified destination folder
        move_file(
            file_path,
            destination,
            get_target_name(selected_doc_type.suffix),
        )


if __name__ == "__main__":
    main()
