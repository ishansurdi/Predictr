# simulation_routes.py - Backend for Trading Simulation Features
from flask import Blueprint, request, jsonify, session
from datetime import datetime, timedelta
from db_connection.db import db
import sys
import os
import numpy as np

# Add the project root to Python path
project_root = os.path.dirname(os.path.dirname(os.path.dirname(__file__)))
if project_root not in sys.path:
    sys.path.append(project_root)

from backend_process.utils.user_helpers import user_helper
from backend_process.predict_stock import predict_stock_price

simulation_bp = Blueprint("simulation", __name__)

print("✅ Simulation Routes blueprint loaded successfully")


# ===== Get User's Virtual Portfolio Summary =====
@simulation_bp.route("/simulation/portfolio", methods=["GET"])
def get_portfolio_summary():
    """Get Virtual Cash, Portfolio Value, Total P/L, Win Rate for user in their currency"""
    try:
        # Get user_id from session
        user_id = session.get("user_id")
        
        # If no user_id, try to get it from email in session
        if not user_id and session.get("user"):
            user_email = session.get("user")
            user_id = user_helper.get_user_id_by_email(user_email)
            if user_id:
                session["user_id"] = user_id
        
        if not user_id:
            return jsonify({"error": "Missing user_id - please log in"}), 401
        
        # Get user's preferred currency (default to INR for simulation)
        user_currency = request.args.get("currency", "INR")
        print(f"💱 Portfolio request - User: {user_id}, Currency: {user_currency}")
        
        # Fetch user's actual stocks from UserStocks collection
        user_stocks = list(db.UserStocks.find({"user_id": user_id}))
        
        # Calculate portfolio metrics - treat all prices as INR directly (no conversion)
        total_invested = 0.0  # Total money invested (qty * buy_price in INR)
        current_portfolio_value = 0.0  # Current market value in INR
        stock_prices = {}  # Cache prices for win rate calculation
        
        for stock in user_stocks:
            qty = float(stock.get("qty", 0))
            buy_price = float(stock.get("buy_price", 0))  # Already in INR
            symbol = stock.get("symbol")
            
            # ALWAYS fetch fresh live price for accurate calculations
            current_price = 0.0
            try:
                import yfinance as yf
                ticker = yf.Ticker(symbol)
                hist = ticker.history(period="1d")
                if not hist.empty:
                    current_price = float(hist['Close'].iloc[-1])  # Treat as INR
                    # Update current price in database
                    db.UserStocks.update_one(
                        {"_id": stock["_id"]},
                        {"$set": {"current_price": current_price, "updated_at": datetime.now()}}
                    )
                else:
                    # Fallback to stored price or buy price
                    current_price = float(stock.get("current_price", buy_price))
            except Exception as e:
                print(f"Error fetching price for {symbol}: {e}")
                # Fallback to stored price or buy price
                current_price = float(stock.get("current_price", buy_price))
            
            # Cache price for win rate calculation
            stock_prices[symbol] = current_price
            
            # Calculate in INR (no conversion needed)
            invested = qty * buy_price
            current_value = qty * current_price
            
            total_invested += invested
            current_portfolio_value += current_value
        
        # Calculate metrics - Virtual Cash starts at ₹100,000
        virtual_cash = 100000.0 - total_invested
        portfolio_value = current_portfolio_value
        total_pl = current_portfolio_value - total_invested
        total_pl_percentage = ((total_pl / total_invested) * 100) if total_invested > 0 else 0
        
        # Calculate Win Rate (stocks in profit) - use cached current prices
        winning_stocks = 0
        total_stocks = len(user_stocks)
        
        for stock in user_stocks:
            buy_price = float(stock.get("buy_price", 0))
            symbol = stock.get("symbol")
            current_price = stock_prices.get(symbol, buy_price)
            if current_price > buy_price:
                winning_stocks += 1
        
        win_rate = (winning_stocks / total_stocks * 100) if total_stocks > 0 else 0
        
        # No exchange rate conversion - all values already in INR
        print(f"✅ Returning portfolio - Currency: {user_currency}, Total Invested: ₹{total_invested:.2f}, Portfolio Value: ₹{portfolio_value:.2f}")
        return jsonify({
            "success": True,
            "data": {
                "virtual_cash": round(virtual_cash, 2),
                "portfolio_value": round(portfolio_value, 2),
                "total_pl": round(total_pl, 2),
                "total_pl_percentage": round(total_pl_percentage, 2),
                "win_rate": round(win_rate, 1),
                "currency": user_currency,
                "exchange_rate": 1.0,  # Always 1.0 since we treat values as INR
                "holdings_count": total_stocks,
                "trades_count": total_stocks
            }
        }), 200
        
    except Exception as e:
        print(f"❌ Error in get_portfolio_summary: {str(e)}")
        return jsonify({"error": f"Failed to fetch portfolio summary: {str(e)}"}), 500


# ===== Run Stock Simulation =====
@simulation_bp.route("/simulation/run", methods=["POST"])
def run_simulation():
    """
    Calculate simulation results for a stock:
    - Initial Investment
    - Predicted Value
    - Estimated Profit
    - ROI (%)
    - Risk Level
    """
    try:
        data = request.get_json()
        
        # Get user_id from session
        user_id = session.get("user_id")
        if not user_id and session.get("user"):
            user_email = session.get("user")
            user_id = user_helper.get_user_id_by_email(user_email)
            if user_id:
                session["user_id"] = user_id
        
        if not user_id:
            return jsonify({"error": "Missing user_id - please log in"}), 401
        
        # Get request parameters
        symbol = data.get("symbol", "").strip().upper()
        quantity = float(data.get("quantity", 0))
        current_price = float(data.get("price", 0))
        timeframe = data.get("timeframe", 30)  # Default to 30 days
        currency = data.get("currency", "USD")
        
        if not symbol or quantity <= 0 or current_price <= 0:
            return jsonify({"error": "Invalid symbol, quantity, or price"}), 400
        
        # Calculate initial investment
        initial_investment = quantity * current_price
        
        # Get ML prediction for the stock
        try:
            prediction_result = predict_stock_price(symbol)
            
            if prediction_result.get("status") == "success":
                predictions = prediction_result.get("predictions", {})
                
                # Select prediction based on timeframe
                if timeframe <= 7:
                    predicted_price = predictions.get("7_day", current_price * 1.05)
                elif timeframe <= 30:
                    predicted_price = predictions.get("30_day", current_price * 1.08)
                elif timeframe <= 90:
                    predicted_price = predictions.get("90_day", current_price * 1.12)
                else:
                    predicted_price = predictions.get("365_day", current_price * 1.15)
            else:
                # If prediction fails, use statistical approach
                print(f"⚠️ Prediction failed for {symbol}, using statistical model")
                predicted_price = current_price * (1 + np.random.normal(0.08, 0.15))
                
        except Exception as e:
            print(f"❌ Error getting prediction: {e}")
            # Fallback to random walk model
            predicted_price = current_price * (1 + np.random.normal(0.08, 0.15))
        
        # Calculate predicted value and profit
        predicted_value = quantity * predicted_price
        estimated_profit = predicted_value - initial_investment
        roi = ((estimated_profit / initial_investment) * 100) if initial_investment > 0 else 0
        
        # Calculate risk level based on stock volatility
        risk_level = "Medium"
        risk_score = 50.0
        
        try:
            import yfinance as yf
            ticker = yf.Ticker(symbol)
            hist = ticker.history(period="3mo")
            
            if not hist.empty:
                # Calculate volatility (standard deviation of returns)
                returns = hist['Close'].pct_change().dropna()
                volatility = returns.std() * np.sqrt(252)  # Annualized volatility
                
                # Calculate beta (if available)
                info = ticker.info
                beta = info.get("beta", 1.0)
                
                # Risk score based on volatility and beta
                risk_score = (volatility * 100 * 0.7) + (beta * 30)
                
                if risk_score < 30:
                    risk_level = "Low"
                elif risk_score < 60:
                    risk_level = "Medium"
                else:
                    risk_level = "High"
                    
        except Exception as e:
            print(f"⚠️ Could not calculate volatility for {symbol}: {e}")
            # Use sector-based risk if volatility calculation fails
            risk_level = "Medium"
            risk_score = 50.0
        
        # Get exchange rate for currency conversion
        exchange_rate = 1.0
        if currency != "USD":
            try:
                import requests
                api_key = os.getenv('EXCHANGE_RATE_API_KEY')
                if api_key:
                    url = f"https://v6.exchangerate-api.com/v6/{api_key}/latest/USD"
                    response = requests.get(url, timeout=5)
                    if response.status_code == 200:
                        data_rate = response.json()
                        exchange_rate = data_rate.get("conversion_rates", {}).get(currency, 1.0)
            except Exception as e:
                print(f"Error fetching exchange rate: {e}")
        
        # Return simulation results
        return jsonify({
            "success": True,
            "data": {
                "symbol": symbol,
                "quantity": quantity,
                "current_price": round(current_price * exchange_rate, 2),
                "predicted_price": round(predicted_price * exchange_rate, 2),
                "initial_investment": round(initial_investment * exchange_rate, 2),
                "predicted_value": round(predicted_value * exchange_rate, 2),
                "estimated_profit": round(estimated_profit * exchange_rate, 2),
                "roi": round(roi, 2),
                "risk_level": risk_level,
                "risk_score": round(risk_score, 1),
                "timeframe": timeframe,
                "currency": currency,
                "exchange_rate": exchange_rate,
                "timestamp": datetime.now().isoformat()
            }
        }), 200
        
    except Exception as e:
        print(f"❌ Error in run_simulation: {str(e)}")
        return jsonify({"error": f"Simulation failed: {str(e)}"}), 500


# ===== Get Portfolio Performance Graph Data =====
@simulation_bp.route("/simulation/performance", methods=["GET"])
def get_portfolio_performance():
    """
    Generate 30-day portfolio value trend data
    Returns array of {date, value} for chart visualization
    """
    try:
        # Get user_id from session
        user_id = session.get("user_id")
        
        if not user_id and session.get("user"):
            user_email = session.get("user")
            user_id = user_helper.get_user_id_by_email(user_email)
            if user_id:
                session["user_id"] = user_id
        
        if not user_id:
            return jsonify({"error": "Missing user_id - please log in"}), 401
        
        # Get parameters
        days = int(request.args.get("days", 30))
        currency = request.args.get("currency", "USD")
        
        # Get user's portfolio
        portfolio = db.SimulationPortfolios.find_one({"user_id": user_id})
        
        if not portfolio:
            # Return default data for new users
            initial_value = 100000.0
            chart_data = []
            for i in range(days):
                date = (datetime.now() - timedelta(days=days-i-1)).strftime("%Y-%m-%d")
                chart_data.append({
                    "date": date,
                    "value": initial_value
                })
            
            return jsonify({
                "success": True,
                "data": {
                    "chart_data": chart_data,
                    "currency": currency,
                    "days": days
                }
            }), 200
        
        # Get historical performance data
        performance_history = portfolio.get("performance_history", [])
        
        # If no historical data, generate it based on trades
        if not performance_history or len(performance_history) < days:
            chart_data = generate_portfolio_history(portfolio, days)
        else:
            # Use existing historical data
            chart_data = performance_history[-days:]
        
        # Get exchange rate for currency conversion
        exchange_rate = 1.0
        if currency != "USD":
            try:
                import requests
                api_key = os.getenv('EXCHANGE_RATE_API_KEY')
                if api_key:
                    url = f"https://v6.exchangerate-api.com/v6/{api_key}/latest/USD"
                    response = requests.get(url, timeout=5)
                    if response.status_code == 200:
                        data_rate = response.json()
                        exchange_rate = data_rate.get("conversion_rates", {}).get(currency, 1.0)
            except Exception as e:
                print(f"Error fetching exchange rate: {e}")
        
        # Apply currency conversion
        for data_point in chart_data:
            data_point["value"] = round(data_point["value"] * exchange_rate, 2)
        
        return jsonify({
            "success": True,
            "data": {
                "chart_data": chart_data,
                "currency": currency,
                "exchange_rate": exchange_rate,
                "days": days,
                "current_value": chart_data[-1]["value"] if chart_data else 100000.0
            }
        }), 200
        
    except Exception as e:
        print(f"❌ Error in get_portfolio_performance: {str(e)}")
        return jsonify({"error": f"Failed to fetch performance data: {str(e)}"}), 500


# ===== Helper Function: Generate Portfolio History =====
def generate_portfolio_history(portfolio, days=30):
    """
    Generate historical portfolio values based on trades and market data
    """
    try:
        initial_value = 100000.0
        current_cash = portfolio.get("virtual_cash", initial_value)
        holdings = portfolio.get("holdings", [])
        trade_history = portfolio.get("trade_history", [])
        
        chart_data = []
        
        # Calculate current portfolio value
        current_value = current_cash
        for holding in holdings:
            try:
                import yfinance as yf
                ticker = yf.Ticker(holding["symbol"])
                hist = ticker.history(period="1d")
                if not hist.empty:
                    current_price = float(hist['Close'].iloc[-1])
                    current_value += current_price * holding["quantity"]
            except:
                current_value += holding.get("avg_price", 0) * holding.get("quantity", 0)
        
        # Generate daily values with realistic fluctuations
        base_value = initial_value
        growth_rate = (current_value - initial_value) / initial_value if initial_value > 0 else 0
        daily_growth = growth_rate / days
        
        for i in range(days):
            date = (datetime.now() - timedelta(days=days-i-1))
            
            # Add some realistic volatility
            volatility = np.random.normal(0, 0.015)  # ~1.5% daily volatility
            day_value = base_value * (1 + daily_growth + volatility)
            
            # Ensure value doesn't go negative
            day_value = max(day_value, initial_value * 0.5)
            
            chart_data.append({
                "date": date.strftime("%Y-%m-%d"),
                "value": round(day_value, 2)
            })
            
            base_value = day_value
        
        # Update portfolio with performance history
        db.SimulationPortfolios.update_one(
            {"user_id": portfolio["user_id"]},
            {
                "$set": {
                    "performance_history": chart_data,
                    "updated_at": datetime.now()
                }
            }
        )
        
        return chart_data
        
    except Exception as e:
        print(f"Error generating portfolio history: {e}")
        # Return flat data on error
        return [
            {
                "date": (datetime.now() - timedelta(days=days-i-1)).strftime("%Y-%m-%d"),
                "value": 100000.0
            }
            for i in range(days)
        ]


# ===== Execute Trade in Simulation =====
@simulation_bp.route("/simulation/trade", methods=["POST"])
def execute_trade():
    """
    Execute a buy/sell trade in the simulation portfolio
    """
    try:
        data = request.get_json()
        
        # Get user_id from session
        user_id = session.get("user_id")
        if not user_id and session.get("user"):
            user_email = session.get("user")
            user_id = user_helper.get_user_id_by_email(user_email)
            if user_id:
                session["user_id"] = user_id
        
        if not user_id:
            return jsonify({"error": "Missing user_id - please log in"}), 401
        
        # Get trade parameters
        symbol = data.get("symbol", "").strip().upper()
        quantity = float(data.get("quantity", 0))
        price = float(data.get("price", 0))
        trade_type = data.get("type", "buy").lower()  # 'buy' or 'sell'
        
        if not symbol or quantity <= 0 or price <= 0:
            return jsonify({"error": "Invalid trade parameters"}), 400
        
        # Get or create portfolio
        portfolio = db.SimulationPortfolios.find_one({"user_id": user_id})
        
        if not portfolio:
            portfolio = {
                "user_id": user_id,
                "virtual_cash": 100000.0,
                "holdings": [],
                "trade_history": [],
                "created_at": datetime.now(),
                "updated_at": datetime.now()
            }
            db.SimulationPortfolios.insert_one(portfolio)
        
        virtual_cash = portfolio.get("virtual_cash", 100000.0)
        holdings = portfolio.get("holdings", [])
        
        if trade_type == "buy":
            # Check if user has enough cash
            total_cost = quantity * price
            if total_cost > virtual_cash:
                return jsonify({"error": "Insufficient virtual cash"}), 400
            
            # Deduct cash
            virtual_cash -= total_cost
            
            # Add to holdings
            existing_holding = next((h for h in holdings if h["symbol"] == symbol), None)
            if existing_holding:
                # Update existing holding
                total_qty = existing_holding["quantity"] + quantity
                total_cost_basis = (existing_holding["avg_price"] * existing_holding["quantity"]) + (price * quantity)
                existing_holding["quantity"] = total_qty
                existing_holding["avg_price"] = total_cost_basis / total_qty
            else:
                # Add new holding
                holdings.append({
                    "symbol": symbol,
                    "quantity": quantity,
                    "avg_price": price,
                    "purchased_at": datetime.now().isoformat()
                })
            
            # Add to trade history
            trade_record = {
                "type": "buy",
                "symbol": symbol,
                "quantity": quantity,
                "price": price,
                "total": total_cost,
                "timestamp": datetime.now().isoformat()
            }
            
        elif trade_type == "sell":
            # Find holding
            holding = next((h for h in holdings if h["symbol"] == symbol), None)
            if not holding or holding["quantity"] < quantity:
                return jsonify({"error": "Insufficient shares to sell"}), 400
            
            # Add cash from sale
            total_proceeds = quantity * price
            virtual_cash += total_proceeds
            
            # Calculate profit
            cost_basis = holding["avg_price"] * quantity
            profit = total_proceeds - cost_basis
            
            # Update holding
            holding["quantity"] -= quantity
            if holding["quantity"] <= 0:
                holdings.remove(holding)
            
            # Add to trade history
            trade_record = {
                "type": "sell",
                "symbol": symbol,
                "quantity": quantity,
                "price": price,
                "total": total_proceeds,
                "profit": profit,
                "profit_percentage": (profit / cost_basis * 100) if cost_basis > 0 else 0,
                "timestamp": datetime.now().isoformat()
            }
        else:
            return jsonify({"error": "Invalid trade type"}), 400
        
        # Update portfolio in database
        db.SimulationPortfolios.update_one(
            {"user_id": user_id},
            {
                "$set": {
                    "virtual_cash": virtual_cash,
                    "holdings": holdings,
                    "updated_at": datetime.now()
                },
                "$push": {
                    "trade_history": trade_record
                }
            }
        )
        
        return jsonify({
            "success": True,
            "message": f"{trade_type.capitalize()} order executed successfully",
            "trade": trade_record,
            "new_cash_balance": round(virtual_cash, 2)
        }), 200
        
    except Exception as e:
        print(f"❌ Error in execute_trade: {str(e)}")
        return jsonify({"error": f"Trade execution failed: {str(e)}"}), 500


# ===== Get Recent Trades =====
@simulation_bp.route("/simulation/trades", methods=["GET"])
def get_recent_trades():
    """Get user's recent stock purchases from UserStocks collection"""
    try:
        # Get user_id from session
        user_id = session.get("user_id")
        
        if not user_id and session.get("user"):
            user_email = session.get("user")
            user_id = user_helper.get_user_id_by_email(user_email)
            if user_id:
                session["user_id"] = user_id
        
        if not user_id:
            return jsonify({"error": "Missing user_id - please log in"}), 401
        
        # Get limit parameter
        limit = int(request.args.get("limit", 10))
        
        # Fetch user's stocks from UserStocks collection
        user_stocks = list(db.UserStocks.find(
            {"user_id": user_id}
        ).sort("created_at", -1).limit(limit))
        
        # Format stocks as trades for frontend
        formatted_trades = []
        for stock in user_stocks:
            qty = float(stock.get("qty", 0))
            buy_price = float(stock.get("buy_price", 0))
            total = qty * buy_price
            
            formatted_trades.append({
                "timestamp": stock.get("created_at", datetime.now()).isoformat() if isinstance(stock.get("created_at"), datetime) else stock.get("date", datetime.now().isoformat()),
                "symbol": stock.get("symbol"),
                "type": "BUY",
                "quantity": qty,
                "price": round(buy_price, 2),
                "total": round(total, 2),
                "profit": None,
                "status": "Filled"
            })
        
        return jsonify({
            "success": True,
            "data": {
                "trades": formatted_trades,
                "count": len(formatted_trades)
            }
        }), 200
        
    except Exception as e:
        print(f"❌ Error in get_recent_trades: {str(e)}")
        return jsonify({"error": f"Failed to fetch trades: {str(e)}"}), 500


# ===== Reset Simulation Portfolio =====
@simulation_bp.route("/simulation/reset", methods=["POST"])
def reset_portfolio():
    """Reset user's simulation portfolio to initial state"""
    try:
        user_id = session.get("user_id")
        if not user_id and session.get("user"):
            user_email = session.get("user")
            user_id = user_helper.get_user_id_by_email(user_email)
            if user_id:
                session["user_id"] = user_id
        
        if not user_id:
            return jsonify({"error": "Missing user_id - please log in"}), 401
        
        # Reset portfolio
        db.SimulationPortfolios.update_one(
            {"user_id": user_id},
            {
                "$set": {
                    "virtual_cash": 100000.0,
                    "holdings": [],
                    "trade_history": [],
                    "performance_history": [],
                    "updated_at": datetime.now()
                }
            },
            upsert=True
        )
        
        return jsonify({
            "success": True,
            "message": "Portfolio reset successfully",
            "virtual_cash": 100000.0
        }), 200
        
    except Exception as e:
        print(f"❌ Error in reset_portfolio: {str(e)}")
        return jsonify({"error": f"Failed to reset portfolio: {str(e)}"}), 500


# ===== Get Trading Statistics =====
@simulation_bp.route("/simulation/stats", methods=["GET"])
def get_trading_stats():
    """
    Calculate trading statistics from user's stock portfolio:
    - Total Trades
    - Winning Trades (stocks in profit)
    - Losing Trades (stocks in loss)
    - Average Trade Size
    - Best Trade (highest profit)
    - Worst Trade (biggest loss)
    """
    try:
        # Get user_id from session
        user_id = session.get("user_id")
        
        if not user_id and session.get("user"):
            user_email = session.get("user")
            user_id = user_helper.get_user_id_by_email(user_email)
            if user_id:
                session["user_id"] = user_id
        
        if not user_id:
            return jsonify({"error": "Missing user_id - please log in"}), 401
        
        # Get user's preferred currency (default to INR)
        user_currency = request.args.get("currency", "INR")
        
        # Fetch all user stocks
        user_stocks = list(db.UserStocks.find({"user_id": user_id}))
        
        if not user_stocks:
            # Return default stats for users with no stocks
            return jsonify({
                "success": True,
                "data": {
                    "total_trades": 0,
                    "winning_trades": 0,
                    "losing_trades": 0,
                    "avg_trade_size": 0.0,
                    "best_trade": 0.0,
                    "worst_trade": 0.0,
                    "currency": user_currency,
                    "exchange_rate": 1.0
                }
            }), 200
        
        # Calculate statistics - treat all values as INR directly
        total_trades = len(user_stocks)
        winning_trades = 0
        losing_trades = 0
        trade_sizes = []
        trade_profits = []
        
        for stock in user_stocks:
            qty = float(stock.get("qty", 0))
            buy_price = float(stock.get("buy_price", 0))  # Already in INR
            symbol = stock.get("symbol")
            
            # ALWAYS fetch fresh live price for accurate statistics
            current_price = 0.0
            try:
                import yfinance as yf
                ticker = yf.Ticker(symbol)
                hist = ticker.history(period="1d")
                if not hist.empty:
                    current_price = float(hist['Close'].iloc[-1])  # Treat as INR
                    # Update in database
                    db.UserStocks.update_one(
                        {"_id": stock["_id"]},
                        {"$set": {"current_price": current_price, "updated_at": datetime.now()}}
                    )
                else:
                    # Fallback to stored price or buy price
                    current_price = float(stock.get("current_price", buy_price))
            except Exception as e:
                print(f"Error fetching price for {symbol}: {e}")
                # Fallback to stored price or buy price
                current_price = float(stock.get("current_price", buy_price))
            
            # Calculate trade size and profit in INR (no conversion)
            trade_size = qty * buy_price
            profit = (current_price - buy_price) * qty
            
            trade_sizes.append(trade_size)
            trade_profits.append(profit)
            
            # Count winning/losing trades
            if profit > 0:
                winning_trades += 1
            elif profit < 0:
                losing_trades += 1
        
        # Calculate metrics
        avg_trade_size = sum(trade_sizes) / len(trade_sizes) if trade_sizes else 0
        best_trade = max(trade_profits) if trade_profits else 0
        worst_trade = min(trade_profits) if trade_profits else 0
        
        # No exchange rate conversion needed - values already in INR
        # Return statistics
        return jsonify({
            "success": True,
            "data": {
                "total_trades": total_trades,
                "winning_trades": winning_trades,
                "losing_trades": losing_trades,
                "avg_trade_size": round(avg_trade_size, 2),
                "best_trade": round(best_trade, 2),
                "worst_trade": round(worst_trade, 2),
                "currency": user_currency,
                "exchange_rate": 1.0  # Always 1.0 since we treat values as INR
            }
        }), 200
        
    except Exception as e:
        print(f"❌ Error in get_trading_stats: {str(e)}")
        return jsonify({"error": f"Failed to fetch trading stats: {str(e)}"}), 500
