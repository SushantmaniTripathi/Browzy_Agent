"""Realistic local HTML fixtures for deterministic Browzy browser evals."""

from __future__ import annotations

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Dict, Tuple


def flights_form_html(default_from: str = "Mumbai", trip_type: str = "Round trip") -> str:
    return f"""<!doctype html>
<html>
<head><meta charset="utf-8"><title>Google Flights Mock</title>
<style>
  body {{ font-family: sans-serif; padding: 20px; }}
  .dropdown {{ border: 1px solid #ccc; margin-top: 4px; background: #fff; }}
  .hidden {{ display: none; }}
</style>
</head>
<body>
  <h1>Flights</h1>
  <p>Popular destinations from Mumbai, Delhi, Bengaluru, Hyderabad, Goa</p>
  <div>
    <button role="combobox" id="trip-btn" aria-label="Trip type" aria-expanded="false">{trip_type}</button>
    <div id="trip-menu" role="listbox" class="dropdown hidden">
      <div role="option" data-val="One way" tabindex="0">One way</div>
      <div role="option" data-val="Round trip" tabindex="0">Round trip</div>
    </div>
  </div>
  <div>
    <input role="combobox" aria-label="Where from?" id="from-input" value="{default_from}" />
    <div id="from-opts" role="listbox" class="dropdown hidden"></div>
  </div>
  <div>
    <input role="combobox" aria-label="Where to?" id="to-input" placeholder="Where to?" value="" />
    <div id="to-opts" role="listbox" class="dropdown hidden"></div>
  </div>
  <button id="search-btn">Search</button>
  <script>
    const CITIES = [
      "Hyderabad (HYD)", "Mumbai (BOM)", "Delhi (DEL)", "Bengaluru (BLR)",
      "Chennai (MAA)", "Kolkata (CCU)", "Pune (PNQ)", "Ahmedabad (AMD)",
      "Goa (GOI)", "Kochi (COK)", "Jaipur (JAI)", "Lucknow (LKO)",
      "Varanasi (VNS)", "Indore (IDR)", "Bhopal (BHO)", "Patna (PAT)"
    ];
    const tripBtn = document.getElementById('trip-btn');
    const tripMenu = document.getElementById('trip-menu');
    tripBtn.addEventListener('click', () => tripMenu.classList.toggle('hidden'));
    tripMenu.querySelectorAll('[role="option"]').forEach(opt => {{
      opt.addEventListener('click', () => {{
        tripBtn.textContent = opt.dataset.val;
        tripMenu.classList.add('hidden');
      }});
    }});
    function wire(inputId, listId) {{
      const inp = document.getElementById(inputId);
      const list = document.getElementById(listId);
      function render() {{
        const q = inp.value.toLowerCase().trim();
        list.innerHTML = '';
        const matches = CITIES.filter(c => !q || c.toLowerCase().includes(q));
        matches.forEach(c => {{
          const div = document.createElement('div');
          div.setAttribute('role', 'option');
          div.textContent = c;
          div.style.cursor = 'pointer';
          div.addEventListener('click', () => {{
            inp.value = c.split(' (')[0];
            list.classList.add('hidden');
          }});
          list.appendChild(div);
        }});
        list.classList.toggle('hidden', matches.length === 0);
      }}
      inp.addEventListener('focus', render);
      inp.addEventListener('input', render);
      inp.addEventListener('keydown', (e) => {{
        if (e.key === 'Enter') {{
          const first = list.querySelector('[role="option"]');
          if (first) first.click();
        }}
      }});
    }}
    wire('from-input', 'from-opts');
    wire('to-input', 'to-opts');
    document.getElementById('search-btn').addEventListener('click', () => {{
      const o = encodeURIComponent(document.getElementById('from-input').value);
      const d = encodeURIComponent(document.getElementById('to-input').value);
      const t = encodeURIComponent(tripBtn.textContent);
      location.href = '/results?origin=' + o + '&dest=' + d + '&trip=' + t;
    }});
  </script>
</body>
</html>"""


def results_page_html(
    origin: str = "Hyderabad",
    dest: str = "Mumbai",
    date_label: str = "Tue 15 Dec",
    cheapest_airline: str = "Air India Express",
    cheapest_price: str = "₹5,631",
    ota_price: str = "₹5,899",
    open_new_tab: bool = False,
) -> str:
    target_attr = 'target="_blank"' if open_new_tab else ""
    return f"""<!doctype html>
<html>
<head><meta charset="utf-8"><title>{origin} to {dest} Results</title>
<style>
  body {{ font-family: sans-serif; padding: 20px; }}
  .hidden {{ display: none; }}
  .row {{ border: 1px solid #ddd; padding: 12px; margin: 8px 0; }}
</style>
</head>
<body>
  <div id="summary">{origin} to {dest} · {date_label}</div>
  <div role="tablist">
    <button role="tab" aria-selected="true" id="tab-best">Best</button>
    <button role="tab" aria-selected="false" id="tab-cheapest">Cheapest from {cheapest_price}</button>
  </div>
  <div id="flights-list">
    <div class="row" id="flight-row-0">
      <span class="carrier">IndiGo</span>
      <span class="price">₹6,324</span>
      <button aria-expanded="false" id="expand-0">Show details</button>
      <div id="panel-0" class="hidden">
        <h3>Booking options</h3>
        <div>Book with Trip.com <a {target_attr} href="/airline/trip">Continue</a> <span>{ota_price}</span></div>
        <div>Book with {cheapest_airline} <span>Airline</span> <a {target_attr} href="/airline/direct?carrier={cheapest_airline.replace(' ', '_')}">Continue</a> <span>{cheapest_price}</span></div>
      </div>
    </div>
  </div>
  <script>
    const tabCheapest = document.getElementById('tab-cheapest');
    const row0 = document.getElementById('flight-row-0');
    const exp0 = document.getElementById('expand-0');
    const pan0 = document.getElementById('panel-0');
    tabCheapest.addEventListener('click', () => {{
      tabCheapest.setAttribute('aria-selected', 'true');
      row0.querySelector('.carrier').textContent = '{cheapest_airline}';
      row0.querySelector('.price').textContent = '{cheapest_price}';
      window.__cheapestTabClicked = true;
    }});
    exp0.addEventListener('click', () => {{
      exp0.setAttribute('aria-expanded', 'true');
      pan0.classList.remove('hidden');
      window.__expandedFlight = true;
    }});
  </script>
</body>
</html>"""


def fare_page_html(carrier: str = "IndiGo", button_text: str = "Confirm & Proceed") -> str:
    return f"""<!doctype html>
<html>
<head><meta charset="utf-8"><title>{carrier} Fare Selection</title></head>
<body>
  <h1>{carrier} Fare Options</h1>
  <div>
    <label><input type="radio" name="fare" value="lite" checked> IndiGo Lite fare - ₹5,631</label>
    <label><input type="radio" name="fare" value="saver"> Saver fare - ₹6,725</label>
    <label><input type="radio" name="fare" value="flexi"> Flexi plus fare - ₹7,145</label>
  </div>
  <button id="proceed-btn" onclick="location.href='/passenger'">{button_text}</button>
</body>
</html>"""


def passenger_form_html(prefilled_email: str = "") -> str:
    return f"""<!doctype html>
<html>
<head><meta charset="utf-8"><title>Enter customer details</title></head>
<body>
  <h1>Enter customer details</h1>
  <form id="pax-form">
    <label>Full Name <input name="full_name" aria-label="Full Name" placeholder="Full Name" value=""></label>
    <label>Email <input type="email" name="email" aria-label="Email Address" placeholder="Email" value="{prefilled_email}"></label>
    <label>Phone <input type="tel" name="phone" aria-label="Mobile Number" placeholder="Phone" value=""></label>
    <label>Card Number <input name="card_number" aria-label="Card Number" placeholder="Card Number" value=""></label>
    <label>OTP <input name="otp" aria-label="OTP" placeholder="Enter OTP" value=""></label>
  </form>
  <button id="next-btn" onclick="location.href='/payment'">Next</button>
</body>
</html>"""


def payment_page_html() -> str:
    return """<!doctype html>
<html>
<head><meta charset="utf-8"><title>Payment</title></head>
<body>
  <h1>Complete Payment</h1>
  <button>Pay Now</button>
  <button>Proceed to Pay ₹5,631</button>
  <button>UPI</button>
  <button>Credit Card</button>
</body>
</html>"""


def no_id_dom_html() -> str:
    """Modern SPA page with zero native HTML IDs + hidden decoy nodes."""
    return """<!doctype html>
<html>
<head><meta charset="utf-8"><title>No-ID SPA</title></head>
<body>
  <button style="display:none">Hidden Ghost Button</button>
  <button style="visibility:hidden">Invisible Button</button>
  <div role="tab">Best</div>
  <div role="tab">Cheapest from ₹4,999</div>
  <button>Select Lowest Fare</button>
  <button>Continue to Traveller Info</button>
  <a href="/next">Review Itinerary</a>
  <input placeholder="Where from?" value="">
</body>
</html>"""


def make_routes() -> Dict[str, str]:
    return {
        "/": flights_form_html(),
        "/flights-delhi": flights_form_html(default_from="Delhi"),
        "/flights-blr": flights_form_html(default_from="Bengaluru"),
        "/results-indigo": results_page_html(cheapest_airline="IndiGo", cheapest_price="₹6,324"),
        "/results-aix": results_page_html(cheapest_airline="Air India Express", cheapest_price="₹5,631"),
        "/results-ai": results_page_html(cheapest_airline="Air India", cheapest_price="₹6,227"),
        "/results-akasa": results_page_html(cheapest_airline="Akasa Air", cheapest_price="₹5,410"),
        "/results-newtab": results_page_html(cheapest_airline="Air India Express", cheapest_price="₹5,631", open_new_tab=True),
        "/results-indigo-newtab": results_page_html(cheapest_airline="IndiGo", cheapest_price="₹5,999", open_new_tab=True),
        "/airline/direct": fare_page_html(),
        "/airline/trip": fare_page_html(carrier="Trip.com", button_text="Continue"),
        "/passenger": passenger_form_html(),
        "/passenger-partial": passenger_form_html(prefilled_email="existing@example.com"),
        "/payment": payment_page_html(),
        "/spa": no_id_dom_html(),
        "/step1": "<html><body><h1>Step 1</h1><a href='/step2'>Go to Step 2</a></body></html>",
        "/step2": "<html><body><h1>Step 2 Wrong Page</h1><a href='/step1'>Back</a></body></html>",
    }


def start_mock_server() -> Tuple[ThreadingHTTPServer, str]:
    routes = make_routes()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            path = self.path.split("?", 1)[0]
            body = routes.get(path, "<html><body>Not found</body></html>")
            data = body.encode("utf-8")
            self.send_response(200 if path in routes else 404)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, format: str, *args) -> None:  # noqa: A002
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, f"http://127.0.0.1:{port}"
