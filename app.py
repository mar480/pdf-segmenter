import io
import re
import zipfile
from pathlib import PurePosixPath

import streamlit as st
from pypdf import PdfReader, PdfWriter


st.set_page_config(page_title="PDF Range Extractor", page_icon="📄", layout="centered")


def make_zip_safe_component(name: str) -> str:
    safe = name.replace("/", "_").replace("\\", "_")
    safe = re.sub(r"[\x00-\x1f\x7f]", "_", safe).strip()
    if not safe or safe in {".", ".."}:
        safe = "unnamed.pdf"
    return safe


def deduplicate_folder_name(base_name: str, seen: dict[str, int]) -> str:
    count = seen.get(base_name, 0) + 1
    seen[base_name] = count
    return base_name if count == 1 else f"{base_name} ({count})"


def parse_ranges(ranges_text: str):
    """
    Parse text like:
    1-5, 18-22, 33-51

    Returns list of tuples:
    [(1, 5), (18, 22), (33, 51)]
    """
    if not ranges_text.strip():
        return []

    parts = [p.strip() for p in ranges_text.split(",") if p.strip()]
    ranges = []

    for part in parts:
        match = re.fullmatch(r"(\d+)\s*-\s*(\d+)", part)
        if not match:
            raise ValueError(f"Invalid range format: '{part}'")

        start = int(match.group(1))
        end = int(match.group(2))

        if start < 1 or end < 1:
            raise ValueError(f"Page numbers must be 1 or greater: '{part}'")

        if start > end:
            raise ValueError(f"Range start must not exceed end: '{part}'")

        ranges.append((start, end))

    return ranges


def validate_ranges_against_pdf(ranges, total_pages: int):
    """
    Ensure:
    - all ranges are within document
    - no overlaps
    - no duplicates
    """
    for start, end in ranges:
        if end > total_pages:
            raise ValueError(
                f"Range {start}-{end} exceeds document length ({total_pages} pages)"
            )

    sorted_ranges = sorted(ranges)
    for i in range(1, len(sorted_ranges)):
        prev_start, prev_end = sorted_ranges[i - 1]
        curr_start, curr_end = sorted_ranges[i]
        if curr_start <= prev_end:
            raise ValueError(
                f"Overlapping or duplicate ranges detected: "
                f"{prev_start}-{prev_end} and {curr_start}-{curr_end}"
            )


def try_read_pdf(uploaded_file):
    try:
        pdf_bytes = uploaded_file.getvalue()
        if not pdf_bytes:
            return None, None, None, "File is empty."

        reader = PdfReader(io.BytesIO(pdf_bytes))

        if reader.is_encrypted:
            return None, None, None, "PDF is encrypted and cannot be processed."

        total_pages = len(reader.pages)
        if total_pages == 0:
            return None, None, None, "PDF contains zero pages."

        return pdf_bytes, reader, total_pages, None

    except Exception as e:
        return None, None, None, f"Unreadable PDF: {e}"


def extract_ranges_to_parts(reader: PdfReader, ranges):
    """
    Returns a list of dicts:
    {
        "range_label": "1-5",
        "start_page": 1,
        "end_page": 5,
        "filename": "1-5.pdf",
        "bytes": ...
    }
    """
    parts = []

    for start_page, end_page in ranges:
        writer = PdfWriter()

        for page_num in range(start_page, end_page + 1):
            writer.add_page(reader.pages[page_num - 1])  # convert to 0-based

        output_buffer = io.BytesIO()
        writer.write(output_buffer)
        output_buffer.seek(0)

        range_label = f"{start_page}-{end_page}"

        parts.append(
            {
                "range_label": range_label,
                "start_page": start_page,
                "end_page": end_page,
                "filename": f"{range_label}.pdf",
                "bytes": output_buffer.getvalue(),
            }
        )

    return parts


def build_zip(processed_results):
    zip_buffer = io.BytesIO()

    with zipfile.ZipFile(zip_buffer, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        for result in processed_results:
            folder = result["zip_folder_name"]
            for part in result["parts"]:
                zip_path = PurePosixPath(folder) / "extracted_ranges" / part["filename"]
                zf.writestr(str(zip_path), part["bytes"])

    zip_buffer.seek(0)
    return zip_buffer


st.title("PDF Range Extractor")
st.write(
    "Upload one or more PDFs, provide page ranges for each file, and download the extracted ranges as a ZIP."
)

uploaded_files = st.file_uploader(
    "Upload PDF files",
    type=["pdf"],
    accept_multiple_files=True,
)

file_configs = []

if uploaded_files:
    st.subheader("Range input per PDF")

    for idx, uploaded_file in enumerate(uploaded_files):
        with st.expander(f"{uploaded_file.name}", expanded=True):
            _, reader, total_pages, error = try_read_pdf(uploaded_file)

            if error:
                st.error(error)
                file_configs.append(
                    {
                        "file": uploaded_file,
                        "valid": False,
                        "error": error,
                        "ranges_text": "",
                    }
                )
            else:
                st.write(f"Total pages: **{total_pages}**")
                ranges_text = st.text_input(
                    f"Page ranges for {uploaded_file.name}",
                    key=f"ranges_{idx}",
                    placeholder="Example: 1-5, 18-22, 33-51",
                )

                file_configs.append(
                    {
                        "file": uploaded_file,
                        "valid": True,
                        "error": None,
                        "ranges_text": ranges_text,
                        "total_pages": total_pages,
                    }
                )

    if st.button("Extract ranges and build ZIP", type="primary"):
        processed_results = []
        failed_results = []
        folder_name_seen = {}

        progress_bar = st.progress(0, text="Starting...")
        status_box = st.empty()

        total_files = len(file_configs)

        for idx, config in enumerate(file_configs, start=1):
            uploaded_file = config["file"]
            status_box.write(f"Processing {idx}/{total_files}: **{uploaded_file.name}**")

            if not config["valid"]:
                failed_results.append(
                    {
                        "original_name": uploaded_file.name,
                        "error": config["error"],
                    }
                )
                progress_bar.progress(idx / total_files, text=f"Processed {idx} of {total_files}")
                continue

            pdf_bytes, reader, total_pages, error = try_read_pdf(uploaded_file)
            if error:
                failed_results.append(
                    {
                        "original_name": uploaded_file.name,
                        "error": error,
                    }
                )
                progress_bar.progress(idx / total_files, text=f"Processed {idx} of {total_files}")
                continue

            try:
                ranges = parse_ranges(config["ranges_text"])
                if not ranges:
                    raise ValueError("No ranges supplied.")

                validate_ranges_against_pdf(ranges, total_pages)

                safe_base_folder = make_zip_safe_component(uploaded_file.name)
                zip_folder_name = deduplicate_folder_name(safe_base_folder, folder_name_seen)

                parts = extract_ranges_to_parts(reader, ranges)

                processed_results.append(
                    {
                        "original_name": uploaded_file.name,
                        "zip_folder_name": zip_folder_name,
                        "total_pages": total_pages,
                        "ranges": ranges,
                        "parts": parts,
                    }
                )

            except Exception as e:
                failed_results.append(
                    {
                        "original_name": uploaded_file.name,
                        "error": str(e),
                    }
                )

            progress_bar.progress(idx / total_files, text=f"Processed {idx} of {total_files}")

        status_box.write("Finished.")

        st.subheader("Summary")

        if processed_results:
            st.success(f"Processed {len(processed_results)} file(s) successfully.")
            for result in processed_results:
                st.write(
                    f"**{result['original_name']}** — "
                    f"{len(result['parts'])} extracted file(s)"
                )
                with st.expander(f"View extracted ranges for {result['original_name']}"):
                    for part in result["parts"]:
                        st.write(f"- {part['filename']}")

        if failed_results:
            st.warning(f"{len(failed_results)} file(s) could not be processed.")
            with st.expander("View failed files"):
                for failure in failed_results:
                    st.write(f"- **{failure['original_name']}**: {failure['error']}")

        if processed_results:
            zip_buffer = build_zip(processed_results)

            st.download_button(
                label="Download ZIP",
                data=zip_buffer,
                file_name="extracted_pdf_ranges.zip",
                mime="application/zip",
            )
        else:
            st.error("No ZIP was created because no PDFs were processed successfully.")