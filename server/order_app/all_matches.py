import csv
import io

HEADER = ["Order ID", "Customer", "City", "Status", "Total", "Items"]


def export_csv(db, rows, status, page):
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\r\n")
    writer.writerow(HEADER)
    for r in rows(db, status, None):
        writer.writerow([r["id"], r["customer"], r["city"], r["status"], r["total"], r["items"]])
    return buf.getvalue()
