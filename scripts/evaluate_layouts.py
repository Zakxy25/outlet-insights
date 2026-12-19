"""How often does the model read an unfamiliar file layout correctly?

    python scripts/evaluate_layouts.py qwen3:8b

Every file below has headings that the built-in name rules cannot place on their own. A file counts
as correct only when the kind, the heading row and every expected column are right.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from outlet_insights import importer, layout_ai  # noqa: E402
from outlet_insights.config import Settings  # noqa: E402
from outlet_insights.llm import OllamaClient  # noqa: E402

# name: (file text, kind, heading row counted from 1, {field: heading})
LAYOUTS = {
    "short forms": ("""Dt,Prtclr,Nos.,Rs,Vch
01/11/2026,Cappuccino,2,380,A101
01/11/2026,Veg Puff,3,180,A102
13/11/2026,Masala Chai,4,360,A103
14/11/2026,Brownie,2,240,A104""", "sales", 1, {"date": "Dt", "item": "Prtclr", "quantity": "Nos.", "amount": "Rs", "bill_no": "Vch"}),
    "Hindi headings": ("""दिनांक,सामान,संख्या,राशि,भुगतान
15/11/2026,Cappuccino,2,380,UPI
15/11/2026,Samosa,4,120,Cash
16/11/2026,Cold Coffee,1,210,Card
16/11/2026,Masala Chai,3,270,UPI""", "sales", 1, {"date": "दिनांक", "item": "सामान", "quantity": "संख्या", "amount": "राशि", "payment_mode": "भुगतान"}),
    "Hindi in Latin letters": ("""Tareekh,Saman,Kitna,Kul Paisa,Dukaan
15/11/2026,Cappuccino,2,380,MI Road
15/11/2026,Samosa,4,120,Tonk Road
16/11/2026,Cold Coffee,1,210,MI Road
17/11/2026,Veg Puff,2,120,Tonk Road""", "sales", 1, {"date": "Tareekh", "item": "Saman", "quantity": "Kitna", "amount": "Kul Paisa", "outlet": "Dukaan"}),
    "database names": ("""txn_ts,sku_desc,sku_cd,units_cnt,gross_inr,tndr_typ
2026-11-15 09:10:00,Cappuccino,1001,2,380,UPI
2026-11-15 09:40:00,Brownie,2004,1,120,CASH
2026-11-16 17:05:00,Veg Club Sandwich,3002,2,440,CARD
2026-11-16 18:20:00,Cafe Latte,1002,3,600,UPI""", "sales", 1, {"date": "txn_ts", "item": "sku_desc", "quantity": "units_cnt", "amount": "gross_inr", "payment_mode": "tndr_typ"}),
    "title lines and codes": ("""CITY CAFE PVT LTD
Report printed 18/12/2026

When,Code,What was sold,How many,Each,Line worth
15/11/2026,C01,Cappuccino,2,190,380
15/11/2026,B04,Brownie,1,120,120
16/11/2026,S02,Veg Club Sandwich,3,220,660
17/11/2026,C02,Cafe Latte,2,200,400""", "sales", 4, {"date": "When", "item": "What was sold", "quantity": "How many", "unit_price": "Each", "amount": "Line worth"}),
    "throwaway register": ("""Day,Thing,Pieces,Why thrown,Who
15/11/2026,Croissant,3,old stock,Ravi
15/11/2026,Veg Club Sandwich,2,left at night,Asha
16/11/2026,Brownie,1,fell down,Ravi
17/11/2026,Muffin,4,left at night,Asha""", "wastage", 1, {"date": "Day", "item": "Thing", "quantity": "Pieces", "reason": "Why thrown", "logged_by": "Who"}),
    "opinions": ("""Posted,Guest,Out of 5,What they said,Where
15/11/2026,Guest 1,4,Lovely coffee and quick service,Google
16/11/2026,Guest 2,2,Waited thirty minutes for a sandwich,Zomato
17/11/2026,Guest 3,5,Best cappuccino in town,Google""", "reviews", 1, {"date": "Posted", "rating": "Out of 5", "review_text": "What they said", "source": "Where"}),
    "making costs": ("""Dish,Type,We spend (Rs),We charge (Rs),Spoils
Croissant,Bakery,45,140,yes
Cappuccino,Hot Coffee,55,190,no
Veg Club Sandwich,Food,90,220,yes
Brownie,Bakery,40,120,yes""", "items", 1, {"item": "Dish", "category": "Type", "unit_cost": "We spend (Rs)", "is_perishable": "Spoils"}),
    "French headings": ("""Jour,Plat,Nombre,Montant,Mode de reglement
15/11/2026,Cappuccino,2,380,Card
15/11/2026,Croissant,4,560,Cash
16/11/2026,Cold Coffee,1,210,UPI
17/11/2026,Brownie,2,240,Cash""", "sales", 1, {"date": "Jour", "item": "Plat", "quantity": "Nombre", "amount": "Montant", "payment_mode": "Mode de reglement"}),
    "no useful headings": ("""A,B,C,D,E
15/11/2026,Cappuccino,2,190,380
15/11/2026,Brownie,3,120,360
16/11/2026,Veg Club Sandwich,2,220,440
17/11/2026,Cafe Latte,4,200,800""", "sales", 1, {"date": "A", "item": "B", "quantity": "C", "unit_price": "D", "amount": "E"}),
    "Spanish": ("""Fecha,Producto,Cantidad,Importe,Turno
15/11/2026,Cappuccino,2,380,Morning
15/11/2026,Brownie,3,360,Morning
16/11/2026,Iced Latte,1,220,Evening
17/11/2026,Veg Puff,5,300,Evening""", "sales", 1, {"date": "Fecha", "item": "Producto", "quantity": "Cantidad", "amount": "Importe"}),
    "German with serial numbers": ("""Nr,Datum,Artikelname,Stueck,Einzelpreis,Summe
1,15/11/2026,Cappuccino,2,190,380
2,15/11/2026,Croissant,3,140,420
3,16/11/2026,Cafe Latte,2,200,400
4,17/11/2026,Brownie,4,120,480""", "sales", 1, {"date": "Datum", "item": "Artikelname", "quantity": "Stueck", "unit_price": "Einzelpreis", "amount": "Summe"}),
    "kitchen slang": ("""On,Ticket,Plate,Covers sold,Took in,Via
15/11/2026,501,Pasta Arrabbiata,2,560,Swiggy
15/11/2026,502,Garlic Bread,1,150,Dine In
16/11/2026,503,Cold Coffee,3,630,Zomato
17/11/2026,504,Cheesecake,2,480,Dine In""", "sales", 1, {"date": "On", "bill_no": "Ticket", "item": "Plate", "quantity": "Covers sold", "amount": "Took in", "channel": "Via"}),
    "two title lines, Hindi register": ("""बर्बादी रजिस्टर
नवंबर 2026
तारीख,चीज़,कितना फेंका,कारण
15/11/2026,Croissant,3,पुराना
15/11/2026,Brownie,1,गिर गया
16/11/2026,Veg Puff,4,बच गया""", "wastage", 3, {"date": "तारीख", "item": "चीज़", "quantity": "कितना फेंका", "reason": "कारण"}),
    "price list with two prices": ("""Menu line,Family,MRP,Ingredients Rs
Cold Coffee,Cold Drinks,210,60
Muffin,Bakery,130,38
Penne Pasta,Food,280,95
Masala Chai,Tea,90,18""", "items", 1, {"item": "Menu line", "category": "Family", "unit_cost": "Ingredients Rs"}),
    "guest book": ("""Visited,Branch visited,Marks,Guest words
15/11/2026,MI Road,5,Wonderful coffee and friendly staff
16/11/2026,Tonk Road,2,The table was sticky
17/11/2026,MI Road,4,Nice place to sit and work
18/11/2026,Tonk Road,1,My order came wrong twice""", "reviews", 1, {"date": "Visited", "outlet": "Branch visited", "rating": "Marks", "review_text": "Guest words"}),
    "tax and discount columns": ("""bizdt,chk,descr,cnt,disc,cgst,sgst,payable
15/11/2026,9001,Cappuccino,2,0,9.5,9.5,399
15/11/2026,9001,Brownie,1,12,2.7,2.7,113.4
16/11/2026,9002,Cafe Latte,3,0,15,15,630
17/11/2026,9003,Veg Puff,2,0,3,3,126""", "sales", 1, {"date": "bizdt", "bill_no": "chk", "item": "descr", "quantity": "cnt", "amount": "payable"}),
    "columns in reverse order": ("""Got,Pcs out,Snack or drink,Shop no,Dated
380,2,Cappuccino,Shop A,15/11/2026
360,3,Brownie,Shop B,15/11/2026
220,1,Iced Latte,Shop A,16/11/2026
300,5,Veg Puff,Shop B,17/11/2026""", "sales", 1, {"amount": "Got", "quantity": "Pcs out", "item": "Snack or drink", "outlet": "Shop no", "date": "Dated"}),
}

# Written after the prompt was finished. If these are ever used to improve it, write new ones.
HELD_OUT = {
    "Italian": ("""Data,Articolo,Pezzi,Prezzo,Totale riga
15/11/2026,Cappuccino,2,190,380
15/11/2026,Brownie,3,120,360
16/11/2026,Iced Latte,2,220,440
17/11/2026,Veg Puff,5,60,300""", "sales", 1, {"date": "Data", "item": "Articolo", "quantity": "Pezzi", "unit_price": "Prezzo", "amount": "Totale riga"}),
    "Gujarati in Latin letters": ("""Tarikh,Vastu,Nang,Rupiya,Chukavani
15/11/2026,Cappuccino,2,380,UPI
15/11/2026,Samosa,4,120,Cash
16/11/2026,Cold Coffee,1,210,Card
17/11/2026,Veg Puff,2,120,UPI""", "sales", 1, {"date": "Tarikh", "item": "Vastu", "quantity": "Nang", "amount": "Rupiya", "payment_mode": "Chukavani"}),
    "system export with ids": ("""loc_id,loc_nm,ord_ref,ord_dttm,mi_nm,mi_qty,mi_net
7,Lake View,88121,15/11/2026 09:12,Cappuccino,2,380
7,Lake View,88122,15/11/2026 09:30,Brownie,1,120
9,Old Town,88123,16/11/2026 18:05,Cafe Latte,3,600
9,Old Town,88124,17/11/2026 19:45,Garlic Bread,2,300""", "sales", 1, {"outlet": "loc_nm", "bill_no": "ord_ref", "date": "ord_dttm", "item": "mi_nm", "quantity": "mi_qty", "amount": "mi_net"}),
    "bin sheet": ("""BIN SHEET - KITCHEN
Dated,Dish binned,Plates,Rupees gone,Explanation
15/11/2026,Penne Pasta,2,190,burnt
16/11/2026,Croissant,6,270,two days old
17/11/2026,Veg Club Sandwich,1,90,fell on floor""", "wastage", 2, {"date": "Dated", "item": "Dish binned", "quantity": "Plates", "waste_value": "Rupees gone", "reason": "Explanation"}),
    "survey export": ("""Submitted,Which cafe,How was it (1-5),Tell us more
15/11/2026,Lake View,5,The cappuccino was perfect
16/11/2026,Old Town,2,Nobody came to take our order
17/11/2026,Lake View,3,Good food but very loud""", "reviews", 1, {"date": "Submitted", "outlet": "Which cafe", "rating": "How was it (1-5)", "review_text": "Tell us more"}),
    "recipe cost sheet": ("""Sr,Recipe,Section,Material Rs,Menu Rs,Goes bad
1,Muffin,Bakery,38,130,Y
2,Espresso,Hot Coffee,30,120,N
3,Penne Pasta,Food,95,280,Y
4,Iced Lemon Tea,Tea,35,150,N""", "items", 1, {"item": "Recipe", "category": "Section", "unit_cost": "Material Rs", "is_perishable": "Goes bad"}),
    "misleading heading": ("""Date,Customer,Product Group,Description,Number,Value
15/11/2026,Walk-in,Hot Coffee,Cappuccino,2,380
15/11/2026,Walk-in,Bakery,Brownie,3,360
16/11/2026,Walk-in,Cold Drinks,Iced Latte,1,220
17/11/2026,Walk-in,Food,Veg Puff,5,300""", "sales", 1, {"date": "Date", "category": "Product Group", "item": "Description", "quantity": "Number", "amount": "Value"}),
    "money first": ("""Collected,Slip,What,x,At
380,71,Cappuccino,2,15/11/2026
360,72,Brownie,3,15/11/2026
220,73,Iced Latte,1,16/11/2026
300,74,Veg Puff,5,17/11/2026""", "sales", 1, {"amount": "Collected", "bill_no": "Slip", "item": "What", "quantity": "x", "date": "At"}),
}

def main() -> None:
    model = sys.argv[1] if len(sys.argv) > 1 else Settings().model
    client = OllamaClient(Settings(model=model))
    if problem := client.problem():
        raise SystemExit(problem)
    for label, layouts in (("Used while writing the prompt", LAYOUTS), ("Held out", HELD_OUT)):
        print(f"\n{label}")
        right, by_rules = check(layouts, client)
        print(f"{model}: {right} of {len(layouts)} layouts fully correct. Name rules alone: {by_rules} of {len(layouts)}.")


def check(layouts: dict, client) -> tuple[int, int]:
    right = by_rules = 0
    for name, (text, kind, header, expected) in layouts.items():
        (sheet, grid), = importer.read_file("test.csv", text.encode()).items()
        # What happens without the model.
        guess = importer.guess_kind(grid, sheet)
        row = importer.find_header(grid, guess) if guess else 0
        by_rules += bool(guess == kind and row == header - 1 and expected.items() <= importer.suggest_mapping(grid, row, guess).items())
        layout = layout_ai.read_layout(grid, client)
        problems = ["no usable answer"] if layout is None else []
        if layout:
            if layout.kind != kind:
                problems.append(f"kind {layout.kind}")
            if layout.header_row != header - 1:
                problems.append(f"heading row {layout.header_row + 1}")
            problems += [f"{f} -> {layout.mapping.get(f)}" for f, h in expected.items() if layout.mapping.get(f) != h]
        right += not problems
        print(f"{'ok  ' if not problems else 'MISS'} {name}" + (f": {'; '.join(problems)}" if problems else ""))
    return right, by_rules


if __name__ == "__main__":
    main()
