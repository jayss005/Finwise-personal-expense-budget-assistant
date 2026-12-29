from pathlib import Path
from docx import Document
from docx.shared import Inches, Pt, RGBColor
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.enum.table import WD_TABLE_ALIGNMENT, WD_CELL_VERTICAL_ALIGNMENT
from docx.oxml import OxmlElement
from docx.oxml.ns import qn


ROOT = Path(r"D:\Agents\Finance-ai")
OUT = ROOT / "Finwise_Project_Report.docx"

IMAGES = {
    "architecture": Path(r"C:\Users\Lenovo\Downloads\Finwise System Architecture Flow.png"),
    "collaboration": Path(r"C:\Users\Lenovo\Downloads\Finwise Multi-Agent Collaboration Workflow.png"),
    "quick_workflow": Path(r"C:\Users\Lenovo\Downloads\Quick Analysis Workflow Infographic.png"),
    "overview": Path(r"C:\Users\Lenovo\AppData\Local\Temp\codex-clipboard-04c910f9-90b9-4fb7-a616-968837ee70af.png"),
    "transactions": Path(r"C:\Users\Lenovo\AppData\Local\Temp\codex-clipboard-0c4813bc-8ee7-4687-9211-970bce68af1d.png"),
    "budgets": Path(r"C:\Users\Lenovo\AppData\Local\Temp\codex-clipboard-9407444b-4b01-4bce-bf1d-79ce801ba6af.png"),
    "goals": Path(r"C:\Users\Lenovo\AppData\Local\Temp\codex-clipboard-91488251-9ec8-48c2-8fc1-fadb8c0cc51c.png"),
    "quick_upload": Path(r"C:\Users\Lenovo\AppData\Local\Temp\codex-clipboard-32fc5347-d8ff-46db-ae16-0b7c7a237ca9.png"),
    "quick_report": Path(r"C:\Users\Lenovo\AppData\Local\Temp\codex-clipboard-586f1425-ebf6-40c8-9546-fe0b98374558.png"),
    "insights": Path(r"C:\Users\Lenovo\AppData\Local\Temp\codex-clipboard-4e4586ea-14d0-45d5-9577-16e3348d9d50.png"),
    "statement_qa": Path(r"C:\Users\Lenovo\AppData\Local\Temp\codex-clipboard-7f82acd1-8a4d-445f-8569-9d7070ca60ab.png"),
}


NAVY = "17365D"
TEAL = "007F7A"
LIGHT_BLUE = "EAF2F8"
PALE = "F5F7FA"
GRAY = "D9D9D9"
TEXT = "1F2937"


def set_cell_shading(cell, fill):
    tc_pr = cell._tc.get_or_add_tcPr()
    shd = OxmlElement("w:shd")
    shd.set(qn("w:fill"), fill)
    tc_pr.append(shd)


def set_cell_border(cell, color=GRAY):
    tc_pr = cell._tc.get_or_add_tcPr()
    borders = tc_pr.first_child_found_in("w:tcBorders")
    if borders is None:
        borders = OxmlElement("w:tcBorders")
        tc_pr.append(borders)
    for edge in ("top", "left", "bottom", "right", "insideH", "insideV"):
        tag = f"w:{edge}"
        element = borders.find(qn(tag))
        if element is None:
            element = OxmlElement(tag)
            borders.append(element)
        element.set(qn("w:val"), "single")
        element.set(qn("w:sz"), "6")
        element.set(qn("w:color"), color)


def set_cell_margins(cell, top=100, start=120, bottom=100, end=120):
    tc = cell._tc
    tc_pr = tc.get_or_add_tcPr()
    tc_mar = tc_pr.first_child_found_in("w:tcMar")
    if tc_mar is None:
        tc_mar = OxmlElement("w:tcMar")
        tc_pr.append(tc_mar)
    for side, value in (("top", top), ("start", start), ("bottom", bottom), ("end", end)):
        node = tc_mar.find(qn(f"w:{side}"))
        if node is None:
            node = OxmlElement(f"w:{side}")
            tc_mar.append(node)
        node.set(qn("w:w"), str(value))
        node.set(qn("w:type"), "dxa")


def set_font(run, size=11, bold=False, color=TEXT, font="Aptos"):
    run.font.name = font
    run._element.rPr.rFonts.set(qn("w:ascii"), font)
    run._element.rPr.rFonts.set(qn("w:hAnsi"), font)
    run.font.size = Pt(size)
    run.font.bold = bold
    run.font.color.rgb = RGBColor.from_string(color)


def add_para(doc, text="", style=None, before=0, after=6, align=None):
    p = doc.add_paragraph(style=style)
    p.paragraph_format.space_before = Pt(before)
    p.paragraph_format.space_after = Pt(after)
    if align is not None:
        p.alignment = align
    if text:
        r = p.add_run(text)
        set_font(r)
    return p


def heading(doc, text, level=1):
    p = doc.add_paragraph(style=f"Heading {level}")
    p.paragraph_format.space_before = Pt(14 if level == 1 else 9)
    p.paragraph_format.space_after = Pt(7)
    r = p.add_run(text)
    set_font(r, size=16 if level == 1 else 12, bold=True, color="000000")
    return p


def body(doc, text, bold_lead=None):
    p = doc.add_paragraph()
    p.paragraph_format.space_after = Pt(7)
    p.paragraph_format.line_spacing = 1.15
    if bold_lead and text.startswith(bold_lead):
        r = p.add_run(bold_lead)
        set_font(r, bold=True)
        r = p.add_run(text[len(bold_lead):])
        set_font(r)
    else:
        r = p.add_run(text)
        set_font(r)
    return p


def bullet(doc, text):
    p = doc.add_paragraph(style="List Bullet")
    p.paragraph_format.space_after = Pt(3)
    r = p.add_run(text)
    set_font(r)
    return p


def styled_table(doc, headers, rows, widths=None):
    table = doc.add_table(rows=1, cols=len(headers))
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    table.style = "Table Grid"
    for i, value in enumerate(headers):
        cell = table.rows[0].cells[i]
        set_cell_shading(cell, NAVY)
        set_cell_border(cell)
        set_cell_margins(cell)
        cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER
        p = cell.paragraphs[0]
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        run = p.add_run(value)
        set_font(run, size=9.5, bold=True, color="FFFFFF")
    for row_idx, row in enumerate(rows):
        cells = table.add_row().cells
        for i, value in enumerate(row):
            cell = cells[i]
            if row_idx % 2:
                set_cell_shading(cell, PALE)
            set_cell_border(cell)
            set_cell_margins(cell)
            cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER
            p = cell.paragraphs[0]
            p.alignment = WD_ALIGN_PARAGRAPH.CENTER if i == 0 else WD_ALIGN_PARAGRAPH.LEFT
            run = p.add_run(str(value))
            set_font(run, size=9.5)
    if widths:
        for row in table.rows:
            for idx, width in enumerate(widths):
                row.cells[idx].width = Inches(width)
    doc.add_paragraph().paragraph_format.space_after = Pt(4)
    return table


def figure(doc, path, caption, width=6.5):
    if not path.exists():
        return
    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p.paragraph_format.space_before = Pt(5)
    p.paragraph_format.space_after = Pt(2)
    p.add_run().add_picture(str(path), width=Inches(width))
    cap = doc.add_paragraph()
    cap.alignment = WD_ALIGN_PARAGRAPH.CENTER
    cap.paragraph_format.space_after = Pt(10)
    run = cap.add_run(caption)
    set_font(run, size=9, color="4B5563", font="Aptos")
    run.italic = True


def code_block(doc, code):
    table = doc.add_table(rows=1, cols=1)
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    cell = table.cell(0, 0)
    set_cell_shading(cell, "F3F4F6")
    set_cell_border(cell, "CBD5E1")
    set_cell_margins(cell, top=120, start=160, bottom=120, end=160)
    p = cell.paragraphs[0]
    p.paragraph_format.space_after = Pt(0)
    run = p.add_run(code)
    set_font(run, size=8.5, color="111827", font="Consolas")
    doc.add_paragraph().paragraph_format.space_after = Pt(3)


def page_break(doc):
    doc.add_page_break()


doc = Document()
section = doc.sections[0]
section.top_margin = Inches(0.72)
section.bottom_margin = Inches(0.7)
section.left_margin = Inches(0.78)
section.right_margin = Inches(0.78)

styles = doc.styles
styles["Normal"].font.name = "Aptos"
styles["Normal"]._element.rPr.rFonts.set(qn("w:ascii"), "Aptos")
styles["Normal"]._element.rPr.rFonts.set(qn("w:hAnsi"), "Aptos")
styles["Normal"].font.size = Pt(10.5)
for style_name in ("Heading 1", "Heading 2", "Heading 3"):
    styles[style_name].font.name = "Aptos Display"
    styles[style_name]._element.rPr.rFonts.set(qn("w:ascii"), "Aptos Display")
    styles[style_name]._element.rPr.rFonts.set(qn("w:hAnsi"), "Aptos Display")

# Cover page
for _ in range(4):
    add_para(doc, "", after=1)
title = doc.add_paragraph(style="Title")
title.alignment = WD_ALIGN_PARAGRAPH.CENTER
title.paragraph_format.space_after = Pt(12)
r = title.add_run("FINWISE")
set_font(r, size=30, bold=True, color="000000", font="Aptos Display")
subtitle = doc.add_paragraph()
subtitle.alignment = WD_ALIGN_PARAGRAPH.CENTER
subtitle.paragraph_format.space_after = Pt(24)
r = subtitle.add_run("AI Powered Personal Expense Budget Assistant")
set_font(r, size=17, bold=True, color="000000", font="Aptos Display")

p = doc.add_paragraph()
p.alignment = WD_ALIGN_PARAGRAPH.CENTER
r = p.add_run("PROJECT REPORT")
set_font(r, size=13, bold=True, color=TEAL)
p.paragraph_format.space_after = Pt(22)

styled_table(doc, ["Project Details", "Information"], [
    ["Subject", "Agentic AI"],
    ["Branch", "Information Technology"],
    ["Academic Year", ""],
    ["Faculty Guide", ""],
], widths=[2.2, 4.3])

add_para(doc, "Team Members", before=14, after=7, align=WD_ALIGN_PARAGRAPH.CENTER)
styled_table(doc, ["Sr. No.", "Name of Team Member", "Roll Number"], [
    ["1", "", ""], ["2", "", ""], ["3", "", ""], ["4", "", ""],
], widths=[0.75, 3.65, 2.1])

for _ in range(3):
    add_para(doc, "", after=1)
p = doc.add_paragraph()
p.alignment = WD_ALIGN_PARAGRAPH.CENTER
r = p.add_run("College Name")
set_font(r, size=12, bold=True, color="000000")
p = doc.add_paragraph()
p.alignment = WD_ALIGN_PARAGRAPH.CENTER
r = p.add_run("University Name")
set_font(r, size=11, color="000000")
page_break(doc)

# Abstract and contents
heading(doc, "Abstract")
body(doc, "Finwise is an AI-powered personal finance application designed to help users record transactions, monitor budgets, track savings goals, and understand spending patterns through a conversational interface. The project combines a React frontend, FastAPI backend, SQLite database, CrewAI-based agents, and Gemini language-model integration. Its central design principle is that language models interpret requests and explain results, while deterministic Python logic performs all financial calculations.")
body(doc, "The application also includes Quick Analysis, a read-only bank-statement CSV workflow. It validates uploaded data, produces deterministic income and expense reports, generates AI-supported insights, supports temporary statement questions, and saves transactions only after the user confirms import. This design improves transparency and reduces the risk of accidental data changes.")

heading(doc, "Contents")
for item in [
    "1. Introduction and Objectives", "2. Framework and Technology Stack", "3. System Architecture", "4. Multi Agent Collaboration", "5. System Design", "6. Flow", "7. Code", "8. Output Screens and Results", "9. Testing", "10. Limitations and Future Scope", "11. Conclusion and References",
]:
    body(doc, item)
page_break(doc)

heading(doc, "1. Introduction and Objectives")
body(doc, "Managing personal expenses manually makes it difficult to see where money is spent, whether category budgets are being followed, and whether savings targets remain achievable. Finwise addresses this problem by combining a financial data-management application with an agent-based natural-language interface.")
heading(doc, "1.1 Objectives", 2)
for text in [
    "Record income, expenses, savings, refunds, and transfers through natural language or CSV imports.",
    "Categorize expenses and provide a monthly financial overview.",
    "Track category budgets and savings goals.",
    "Use deterministic Python calculations for balances, affordability, recurring costs, and what-if scenarios.",
    "Use AI agents to interpret requests and explain verified calculations in simple language.",
    "Provide a safe Quick Analysis workflow for bank-statement CSV files before importing any data.",
]: bullet(doc, text)

heading(doc, "2. Framework and Technology Stack")
styled_table(doc, ["Layer", "Technology", "Purpose"], [
    ["Frontend", "React, Vite, Tailwind CSS", "Dashboard, transaction pages, chat, Quick Analysis interface"],
    ["Backend", "Python, FastAPI, Uvicorn", "REST APIs, request handling, validation, orchestration"],
    ["Agents", "CrewAI, Gemini", "Intent extraction, planning support, insight generation"],
    ["Database", "SQLite", "Transactions, budgets, and goals"],
    ["Calculations", "Python", "Financial summary, affordability, budgets, goals, recurring expenses"],
    ["Data Import", "Python CSV module", "CSV parsing, normalization, duplicate detection"],
], widths=[1.2, 2.0, 3.3])
page_break(doc)

heading(doc, "3. System Architecture")
body(doc, "The architecture separates language understanding from numerical processing. The frontend sends a user request to FastAPI. The Financial Analyzer Agent extracts structured intent and parameters. Python then performs the calculations using SQLite data, after which specialized agents explain the verified results.")
figure(doc, IMAGES["architecture"], "Figure 1. Finwise system architecture and the LLM interprets, Python calculates, LLM explains principle.")

heading(doc, "4. Multi Agent Collaboration")
body(doc, "The Financial Analyzer Agent identifies the user's intent and extracts transaction details. The Budget and Goal Planner Agent works with deterministic Python results for budgets, savings goals, affordability, recurring expenses, and what-if scenarios. The Insight and Advice Agent converts those verified results into concise natural-language responses.")
figure(doc, IMAGES["collaboration"], "Figure 2. Collaboration between agents, the Python calculation layer, and the SQLite database.")
page_break(doc)

heading(doc, "5. System Design")
heading(doc, "5.1 Data Model", 2)
styled_table(doc, ["Area", "Key Fields", "Purpose"], [
    ["Transactions", "description, amount, type, category, date, frequency", "Stores financial activity for analysis and monthly summaries"],
    ["Budgets", "category, amount", "Stores category-wise spending limits"],
    ["Goals", "name, target, current, deadline", "Tracks target savings and progress"],
], widths=[1.25, 3.15, 2.1])
heading(doc, "5.2 Interface Design", 2)
body(doc, "The React interface contains five principal areas: Overview, Transactions, Budgets, Goals, and Quick Analysis. The Overview uses a month selector so displayed summaries and chat-based analysis use the same financial period. Quick Analysis is intentionally isolated from saved finance data until the user confirms import.")

heading(doc, "6. Flow")
body(doc, "Finwise has two connected flows: the main finance-assistant flow and the protected Quick Analysis flow. Both use AI to understand and explain, while Python produces the financial values used in the response.")
heading(doc, "6.1 Main Finance Assistant Flow", 2)
body(doc, "1. The user records a transaction or asks a question through the React interface. 2. FastAPI sends the request to the Financial Analyzer Agent to identify the intent and required values. 3. Python and SQLite retrieve or calculate the relevant financial data. 4. The Budget and Goal Planner evaluates budgets, savings goals, affordability, recurring expenses, and what-if scenarios. 5. The Insight and Advice Agent explains the verified result in clear language. 6. The result is shown in the dashboard or chat.")
heading(doc, "6.2 Quick Analysis Flow", 2)
body(doc, "1. The user uploads a bank-statement CSV file. 2. The system detects and validates the available columns. 3. If a value or transaction direction is unclear, the user is asked for clarification. 4. A read-only preview and deterministic financial report are generated. 5. AI insights and temporary statement questions use the calculated report. 6. Transactions are saved to SQLite only if the user explicitly confirms import.")
figure(doc, IMAGES["quick_workflow"], "Figure 3. Quick Analysis workflow from CSV upload through optional user-confirmed import.")

heading(doc, "7. Code")
body(doc, "The following code extracts show how Finwise keeps the selected dashboard month aligned with chat analysis and how Quick Analysis keeps statement calculations deterministic. The complete project contains the React frontend, FastAPI backend, agent modules, data-access functions, and CSV-processing utilities.")
heading(doc, "7.1 Month Consistent Dashboard and Chat Code", 2)
body(doc, "The selected dashboard month is included in the chat request. The planner receives this month and applies the same filter to the financial summary, current transactions, budget status, recurring payments, affordability, and what-if calculations. This prevents a selected historical month from being displayed on the dashboard while the assistant analyzes another month.")
code_block(doc, "// Frontend chat request\nbody: JSON.stringify({\n  message: userText,\n  month: selectedMonth,\n})\n\n# Planner calculation\ndef calculate_plan(question_type=None, amount=None, month=None):\n    summary = get_financial_summary(month)\n    current_month = month or date.today().strftime('%Y-%m')")

heading(doc, "7.2 Deterministic Quick Analysis", 2)
body(doc, "Quick Analysis validates the CSV structure and derives financial totals in Python. It calculates income, expenses after refunds, savings, category spending, largest expenses, recurring patterns, and monthly breakdowns. The report is sent to the advisor as calculated data; the raw file is not used for the language-model explanation.")
code_block(doc, "actual_expenses = expenses - refunds\navailable_balance = income - actual_expenses - savings\n\n# Example report values\n# category_breakdown, largest_expenses, recurring_expenses")

heading(doc, "7.3 Statement Purchase Feasibility", 2)
body(doc, "For a statement question such as whether a laptop can be afforded, the system first calculates available balance, average monthly surplus, projected balance for a stated timeframe, and any shortfall. The advisor then explains whether the purchase is realistic and may suggest delaying the purchase, lowering the target, or increasing the planned surplus. This retains the separation between numerical facts and conversational advice.")

heading(doc, "8. Output Screens and Results")
heading(doc, "8.1 Monthly Overview and Conversational Analysis", 2)
body(doc, "The September 2026 overview shows income of Rs. 35,000, expenses of Rs. 23,077, and an available balance of Rs. 11,923. The assistant response uses the same selected month and reports matching figures, budget status, and goal progress.")
figure(doc, IMAGES["overview"], "Figure 4. Month-consistent dashboard and financial analysis response.", width=6.45)

heading(doc, "8.2 Transaction, Budget, and Goal Management", 2)
figure(doc, IMAGES["transactions"], "Figure 5. Transactions page with imported expense records.", width=6.45)
figure(doc, IMAGES["budgets"], "Figure 6. Budget status for the food category.", width=6.45)
figure(doc, IMAGES["goals"], "Figure 7. Savings-goal progress for a laptop.", width=6.45)
page_break(doc)

heading(doc, "8.3 Quick Analysis Validation and Report", 2)
body(doc, "The selected CSV contains 22 records and exposes date, description, amount, and type fields. The system validates these fields before generating a report. The report shows income of Rs. 1,27,500, expenses of Rs. 39,145, savings of Rs. 18,000, and available balance of Rs. 70,355 for the uploaded statement.")
figure(doc, IMAGES["quick_upload"], "Figure 8. Quick Analysis file validation and read-only preview.", width=6.45)
figure(doc, IMAGES["quick_report"], "Figure 9. Deterministic statement report with category and recurring-expense analysis.", width=6.45)
page_break(doc)

heading(doc, "8.4 AI Insights and Temporary Statement Questions", 2)
body(doc, "The AI insight panel summarizes cash flow, largest spending areas, and recurring expenses from the calculated report. The temporary Q&A feature answers questions only from the uploaded statement. It does not modify saved transactions until the user explicitly chooses import.")
figure(doc, IMAGES["insights"], "Figure 10. AI-generated insights based on verified statement calculations.", width=6.45)
figure(doc, IMAGES["statement_qa"], "Figure 11. Temporary statement affordability question with a practical delay estimate and explicit import option.", width=6.45)
page_break(doc)

heading(doc, "9. Testing")
styled_table(doc, ["Test Case", "Expected Result", "Observed Result"], [
    ["Monthly overview", "Dashboard and assistant use the selected month", "September values match in both views"],
    ["Transaction import", "CSV records are stored once and duplicates are skipped", "Duplicate-aware import workflow available"],
    ["Budget monitoring", "Spending is compared with category limit", "Food budget shows spending, remaining amount, and usage percentage"],
    ["Goal tracking", "Target, current savings, remaining amount, and progress are shown", "Laptop goal reports 16.67 percent progress"],
    ["Quick Analysis", "CSV is reviewed without automatic database changes", "22 records validated before optional import"],
    ["Statement affordability", "Verified numbers support a practical answer", "Laptop question identifies a shortfall and approximate delay"],
], widths=[1.55, 2.95, 2.0])

heading(doc, "10. Limitations and Future Scope")
for text in [
    "The current version supports CSV statements; bank-specific PDF extraction and OCR are future enhancements.",
    "The application has no authentication or multiple user profiles in the current version.",
    "Financial advice is informational and is not a replacement for a professional financial adviser.",
    "Potential future work includes bank API integration, cloud storage, richer visualizations, notifications, mobile support, and forecasting.",
]: bullet(doc, text)

heading(doc, "11. Conclusion")
body(doc, "Finwise demonstrates a practical multi-agent personal-finance system in which AI supports language understanding and explanation while deterministic Python logic protects the accuracy of financial calculations. The application provides transaction management, budgeting, goal tracking, CSV import, and a safe Quick Analysis feature. Its design makes the flow of information visible, preserves user control over statement imports, and produces financially grounded conversational responses.")

heading(doc, "References")
for ref in [
    "React Documentation. https://react.dev/",
    "FastAPI Documentation. https://fastapi.tiangolo.com/",
    "CrewAI Documentation. https://docs.crewai.com/",
    "Google Gemini API Documentation. https://ai.google.dev/",
    "SQLite Documentation. https://www.sqlite.org/docs.html",
]: body(doc, ref)

footer = section.footer.paragraphs[0]
footer.alignment = WD_ALIGN_PARAGRAPH.CENTER
r = footer.add_run("Finwise Project Report")
set_font(r, size=8.5, color="6B7280")

doc.save(OUT)
print(OUT)
