import streamlit as st
import pandas as pd
import re
import io
import smtplib
import zipfile
from email.mime.multipart import MIMEMultipart
from email.mime.application import MIMEApplication
from email.mime.text import MIMEText
from pypdf import PdfReader, PdfWriter

st.set_page_config(page_title="IPPIS Payslip Splitter & Mailer", layout="wide")
st.title("📄 IPPIS Payslip Splitter & Auto-Mailer")
st.caption("Upload Bulk PDF + Staff List -> Split by IPPIS Number -> Email Individually")

# --- Sidebar: Email Settings ---
st.sidebar.header("⚙️ Email Settings (SMTP)")
smtp_server = st.sidebar.text_input("SMTP Server", "smtp.gmail.com")
smtp_port = st.sidebar.number_input("Port", value=587)
sender_email = st.sidebar.text_input("Sender Email")
sender_password = st.sidebar.text_input("App Password", type="password", help="For Gmail, use App Password not normal password")
email_subject = st.sidebar.text_input("Subject", "Your Payslip for {month}")
email_body = st.sidebar.text_area("Body", "Dear {name},\n\nPlease find attached your payslip for {month}.\n\nRegards,\nPayroll Unit")

# --- Step 1: Uploads ---
col1, col2 = st.columns(2)
with col1:
    bulk_pdf = st.file_uploader("1. Upload Bulk Payslip PDF (IPPIS)", type=["pdf"])
with col2:
    staff_file = st.file_uploader("2. Upload Staff List (Excel/CSV)", type=["xlsx", "csv"])

month = st.text_input("Payslip Month e.g. November 2026", "November 2026")

def extract_ippis_number(text):
    # IPPIS formats seen on real payslips:
    # IPPIS Number: 123456
    # IPPIS No: 123456
    # IPPIS No. 123456
    # IPPIS ID: 123456
    # IPPIS: 123456
    patterns = [
        r"IPPIS\s*(?:Number|No\.?|ID|Num\.?)?\s*[:#\-]?\s*(\d{4,10})",
        r"IPPIS\s*Number\s*[:#]?\s*(\w+)",
        r"Employee\s*IPPIS\s*[:#]?\s*(\w+)",
        # Fallback - old Staff ID, only if no IPPIS found
        r"Staff\s*ID\s*[:#]?\s*(\w+)",
        r"Staff\s*No\.?\s*[:#]?\s*(\w+)",
    ]
    for pat in patterns:
        m = re.search(pat, text, re.IGNORECASE)
        if m:
            return m.group(1).strip()
    return None

def split_pdf(pdf_bytes):
    reader = PdfReader(io.BytesIO(pdf_bytes))
    splits = {}  # ippis_number -> list of pages
    current_id = None
    current_pages = []

    for i, page in enumerate(reader.pages):
        text = page.extract_text() or ""
        found_id = extract_ippis_number(text)

        # If new IPPIS Number found and we already have pages, save previous
        if found_id and found_id != current_id and current_pages:
            splits[current_id] = current_pages
            current_pages = []

        if found_id:
            current_id = found_id

        if not current_id:
            current_id = "UNKNOWN"

        current_pages.append(i)

    if current_pages and current_id:
        splits[current_id] = current_pages

    return reader, splits

def create_single_pdf(reader, page_indices):
    writer = PdfWriter()
    for idx in page_indices:
        writer.add_page(reader.pages[idx])
    buf = io.BytesIO()
    writer.write(buf)
    buf.seek(0)
    return buf.getvalue()

if bulk_pdf and staff_file:
    if staff_file.name.endswith('.csv'):
        df = pd.read_csv(staff_file, dtype=str)
    else:
        df = pd.read_excel(staff_file, dtype=str)

    df.columns = [c.strip() for c in df.columns]
    st.subheader("Staff List Preview")
    st.dataframe(df.head())

    c1, c2, c3 = st.columns(3)
    with c1:
        id_col = st.selectbox("IPPIS Number Column", df.columns)
    with c2:
        name_col = st.selectbox("Name Column", df.columns)
    with c3:
        email_col = st.selectbox("Email Column", df.columns)

    if st.button("🔍 SPLIT PDF NOW", type="primary"):
        with st.spinner("Splitting by IPPIS Number..."):
            reader, splits = split_pdf(bulk_pdf.read())
            st.session_state['reader'] = reader
            st.session_state['splits'] = splits
            st.session_state['df'] = df
            st.session_state['cols'] = (id_col, name_col, email_col)
            st.success(f"Found {len(splits)} payslips in PDF!")

if 'splits' in st.session_state:
    splits = st.session_state['splits']
    reader = st.session_state['reader']
    df = st.session_state['df']
    id_col, name_col, email_col = st.session_state['cols']

    staff_map = {str(row[id_col]).strip(): row for _, row in df.iterrows()}
    rows = []
    pdf_store = {}

    for ippis_no, pages in splits.items():
        row = staff_map.get(str(ippis_no).strip())
        name = row[name_col] if row is not None else "NOT FOUND"
        email = row[email_col] if row is not None else ""
        pdf_bytes = create_single_pdf(reader, pages)
        pdf_store[ippis_no] = pdf_bytes
        rows.append({
            "IPPIS Number": ippis_no,
            "Name": name,
            "Email": email,
            "Pages": len(pages),
            "Status": "✅ Matched" if row is not None else "❌ Unmatched",
            "Select": True if row is not None else False
        })

    st.session_state['pdf_store'] = pdf_store
    st.subheader("2. Review Before Sending")
    edited = st.data_editor(pd.DataFrame(rows), use_container_width=True)
    st.session_state['edited'] = edited

    if st.button("📥 Download All Split PDFs as ZIP"):
        zip_buf = io.BytesIO()
        with zipfile.ZipFile(zip_buf, 'w') as z:
            for sid, b in pdf_store.items():
                z.writestr(f"IPPIS_{sid}.pdf", b)
        st.download_button("Download ZIP", zip_buf.getvalue(), "split_ippis_payslips.zip", "application/zip")

    st.divider()
    st.subheader("3. Send Emails")
    if st.button("📧 SEND TO SELECTED STAFF", type="primary"):
        if not sender_email or not sender_password:
            st.error("Please enter Sender Email & App Password in sidebar")
        else:
            edited_df = st.session_state['edited']
            to_send = edited_df[(edited_df['Select']==True) & (edited_df['Status'].str.contains("Matched"))]
            progress = st.progress(0)
            log = []
            try:
                server = smtplib.SMTP(smtp_server, smtp_port)
                server.starttls()
                server.login(sender_email, sender_password)

                for count, (idx, r) in enumerate(to_send.iterrows()):
                    try:
                        msg = MIMEMultipart()
                        msg['From'] = sender_email
                        msg['To'] = r['Email']
                        msg['Subject'] = email_subject.format(month=month, name=r['Name'])
                        body = email_body.format(month=month, name=r['Name'])
                        msg.attach(MIMEText(body, 'plain'))

                        part = MIMEApplication(pdf_store[r['IPPIS Number']], Name=f"Payslip_{r['IPPIS Number']}.pdf")
                        part['Content-Disposition'] = f'attachment; filename="Payslip_IPPIS_{r["IPPIS Number"]}_{month}.pdf"'
                        msg.attach(part)

                        server.send_message(msg)
                        log.append(f"✅ {r['Name']} - {r['Email']} - Sent")
                    except Exception as e:
                        log.append(f"❌ {r['Name']} - {r['Email']} - Failed: {e}")
                    progress.progress((count+1)/len(to_send) if len(to_send)>0 else 1)

                server.quit()
                st.success("Done!")
                for l in log:
                    st.write(l)
            except Exception as e:
                st.error(f"SMTP Login Failed: {e}")

st.info("💡 Tip: Your bulk PDF must contain 'IPPIS Number: 123456' or 'IPPIS No: 123456' on each payslip first page. If your payslip writes it differently, copy one line exactly from your payslip and send it to me, I will adjust the pattern.")
