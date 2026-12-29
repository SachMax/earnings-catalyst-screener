def match_orders(orders):
    """
    orders: list of dicts, each like {"id": int, "side": "BUY"|"SELL", "price": int, "qty": int}
    Returns: list of trade dicts, each like {"buy_id": int, "sell_id": int, "price": int, "qty": int}
    """
    # TODO: implement the matching engine
    sell_order = []
    buy_order = []
    trades = []
    remainder = []
    processed = []

    for order in orders:

        price = order["price"]
        id = order["id"]
        qty = order["qty"]

        if order["side"] == "BUY":
            sell_order.sort()
            while (qty > 0 and sell_order and sell_order[0][0] <= price):

                if (sell_order[0][2] < qty):
                    trade_qty = sell_order[0][2]
                    remaining = qty - trade_qty
                    qty = remaining
                    
                    trades.append({
                        "buy_id": id,
                        "sell_id": sell_order[0][1],
                        "price": sell_order[0][0],
                        "qty": trade_qty})
                    
                    processed.append(sell_order.pop(0))
                        
                elif (sell_order[0][0] > qty):
                    trade_qty = qty
                    sell_order[0][2] -= trade_qty
                    qty = 0
                    
                    trades.append({
                        "buy_id": id,
                        "sell_id": sell_order[0][1],
                        "price": sell_order[0][0],
                        "qty": trade_qty})
                        
                else:
                    trade_qty = qty
                    
                    trades.append({
                        "buy_id": id,
                        "sell_id": sell_order[0][1],
                        "price": sell_order[0][0],
                        "qty": trade_qty})
                    
                    processed.append(sell_order.pop(0))
            if qty > 0:
                buy_order.append([price, id, qty])
        else:

                buy_order.sort(reverse=True)

                while (qty > 0 and buy_order and buy_order[0][0] >= price):
    
                    if (buy_order[0][2] < qty):
                        trade_qty = buy_order[0][2]
                        remaining = qty - trade_qty
                        qty = remaining
                        
                        trades.append({
                            "buy_id": buy_order[0][1],
                            "sell_id": id,
                            "price": buy_order[0][0],
                            "qty": trade_qty})
                        
                        processed.append(buy_order.pop(0))
                            
                    elif (buy_order[0][2] > qty):
                        trade_qty = qty
                        buy_order[0][2] -= trade_qty
                        qty = 0
                        
                        trades.append({
                            "buy_id": buy_order[0][1],
                            "sell_id": id,
                            "price": buy_order[0][0],
                            "qty": trade_qty})
                            
                    else:
                        trade_qty = qty
                        
                        trades.append({
                            "buy_id": buy_order[0][1],
                            "sell_id": id,
                            "price": buy_order[0][0],
                            "qty": trade_qty})
                        
                        processed.append(buy_order.pop(0))
                if qty > 0:
                    sell_order.append([price, id, qty])

    remainder.extend(buy_order)
    remainder.extend(sell_order)
    buy_order.clear()
    sell_order.clear()
                          
    return trades


sample_orders = [
    {"id": 1, "side": "SELL", "price": 10, "qty": 5},
    {"id": 2, "side": "BUY", "price": 12, "qty": 3},
]
print(match_orders(sample_orders))
