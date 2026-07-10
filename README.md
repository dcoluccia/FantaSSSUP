# FantaCycling Web App

Local Flask app seeded from `fantatour2026.xlsx`.

Run with Anaconda Python:

```bash
/opt/anaconda3/bin/python app.py
```

Then open `http://127.0.0.1:5001`.

The app stores edits in `data/fantasy_state.json`.
Saved editions are mirrored in `data/tours/` and can be switched from the edition selector in the header.

In admin mode:
- **New fanta-grand tour** creates a blank race setup, empty auction, empty lineups, and empty results.
- **Delete fanta-grand tour** removes the active saved edition and loads another one if available.
- **Fetch PCS Date** manually fetches stage date/start data from ProCyclingStats for all configured stages in the selected race/year.
- **Reset from workbook** restores the spreadsheet's setup and clears the auction.
- **Scoring** allocates points by entering result codes for each rider/stage. Anyone can enter scoring codes; codes come from the admin-only point scheme, for example `C1`, `GPM11`, or `GN`.
- **Fetch PCS Scoring** manually fills the selected stage from PCS classification and complementary result pages where rider names match the auction roster.

Point schemes are race-specific. The app seeds Tour from `fantatour2026.xlsx`, Giro from `fantagiro2026.xlsx`, and Vuelta from `fantavuelta2025.xlsx` when creating or loading matching editions.

Main workflow:
- **Setup**: race dates, stage metadata, and admin point scheme.
- **Auction**: manually add teams and sold riders.
- **Formation**: choose starters/captain for a stage.
- **Scoring**: enter result codes that allocate points, in a per-stage version of the spreadsheet's `basedati` layout. PCS imports sort rows by complementary results, stage result, then jersey/classification codes.
- **Standings**: general team classification, with expandable rider details for each team.

Admin mode uses `FANTACYCLING_ADMIN_PASSWORD`; if unset, the local default is `fantacycling`.
