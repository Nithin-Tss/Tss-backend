# Admin guide

How to do common jobs in the store admin. Written from the admin's own screens and from the default
(starter) theme's section files; a custom theme may use other labels. Each entry is one task.
Format: `task`, `keywords`, `open` (a key from actions.py, never a path), `steps`, and an optional `note`.
Every label below is quoted from the admin source or a theme file; do not add one that is not.

## logo-text
task: Change the logo text in the header
keywords: logo, logo text, brand name, store name, header text, name in header, site name
open: customize
steps:
1. Open the Online Store page and click "Edit theme" on your theme.
2. In the list on the left, under "Header", click the "Header" row (Announcement, logo and navigation).
3. Find "Logo text" and type your text.
4. Wait a moment: changes in the customizer are saved automatically.
note: Leave "Logo text" empty to show your store name. If "Logo image" is set, the image is shown instead of the text. The file behind this is sections/header.liquid.

## logo-image
task: Use a logo image in the header
keywords: logo image, logo picture, upload logo, change logo, logo size, logo height, logo position, logo left, logo centre
open: customize
steps:
1. Open the Online Store page and click "Edit theme" on your theme.
2. Under "Header", click the "Header" row.
3. Set "Logo image" to your picture.
4. Use "Logo image height" to change its size, and "Logo position" to choose Left or Centred.
note: The image is shown instead of the logo text. Changes save automatically.

## announcement-bar
task: Change or hide the announcement bar
keywords: announcement, announcement bar, banner, top banner, notice, promo bar, announcement text, free delivery banner
open: customize
steps:
1. Open the Online Store page and click "Edit theme" on your theme.
2. Under "Header", click the "Header" row.
3. Type your message in "Announcement text".
4. Optional: "Announcement link" makes the whole banner a link. "Announcement colour" and "Announcement text colour" change the colours.
5. To hide the bar, clear "Announcement text".
note: The banner sits above the header. Changes save automatically. The file behind this is sections/header.liquid.

## header-menu-links
task: Add or change the links in the header menu
keywords: header menu, navigation, nav, menu link, header links, add link, top menu, main menu links
open: customize
steps:
1. Open the Online Store page and click "Edit theme" on your theme.
2. Under "Header", click the "Header" row.
3. In "Blocks", click "+ Add block" and choose "Menu link".
4. Set "Label" (the text shoppers see) and "Link" (a page of your store such as /collections/all, or a full web address).
5. Click an existing "Menu link" block to change its "Label" or "Link".
note: The header has room for up to 12 blocks. "Show the navigation menu" turns the menu on or off. With no menu links, "Collections in the automatic menu" sets how many collections are listed. Changes save automatically.

## footer
task: Edit the footer
keywords: footer, copyright, utility bar, footer links, footer text, footer logo, contact details in footer, phone in footer, bottom of page
open: customize
steps:
1. Open the Online Store page and click "Edit theme" on your theme.
2. In the list on the left, click the "Footer" row (Links, social and copyright).
3. For the line at the very bottom, change "Copyright line". Leave it empty to show the year and the store name.
4. For a thin strip with contact details, tick "Show the utility bar", then fill "Utility bar text", "Phone number" and "Email address".
5. For the footer's content, use "Blocks" and add as many as you like: "Logo and text", "Menu column", "Social links", "Text", "Newsletter" and "Payment icons". In a "Menu column", add links and pick where each goes, or choose "A menu in Admin > Menus" to follow one of your menus. In "Social links", add a network and its address for each icon.
6. For the line at the bottom, tick which policies to link. "Accordion on mobile" folds the menu columns on phones.
note: Changes save automatically. The file behind this is sections/footer.liquid.

## edit-theme-code
task: Edit theme code (the code editor)
keywords: code, theme code, edit code, code editor, liquid, css, javascript, html, template file, edit file, custom code
open: code
steps:
1. Open the Online Store page, click the "⋯" menu on your theme and choose "Edit code".
2. In the file list on the left, open a folder (layout, sections, snippets or templates) and click a file. The "Search" box finds files.
3. Edit the file in the editor.
4. Click "Save" (or press Ctrl+S, Cmd+S on a Mac).
5. To go back, click "Return to theme customizer".
note: A saved file is live on your store straight away. "History" shows the last 20 versions of the open file. Only .liquid, .css, .js and .json files are allowed. "New File" and "New Folder" are at the top of the file list.

## edit-header-footer-code
task: Edit the header or footer in code
keywords: header code, footer code, header.liquid, footer.liquid, edit header html, edit footer html, header file, footer file
open: code
steps:
1. Open the Online Store page, click the "⋯" menu on your theme and choose "Edit code".
2. Open the "sections" folder.
3. For the header (announcement bar, logo, navigation) open "header.liquid". For the footer open "footer.liquid".
4. Edit the file and click "Save".
note: These two files also define the options shown in the customizer. After you save, the customizer's Header or Footer options follow the file. The customizer's "Header" and "Footer" rows also have an "Edit code" link that opens the same file.

## add-product
task: Add a product
keywords: add product, new product, create product, product, list a bottle, add item, upload product, new item
open: add_product
steps:
1. Open "Products" and click "Add product".
2. Under "Basic info", fill in "Product name" and "About this product".
3. Add pictures under "Media".
4. Under "Pricing", set "Selling price".
5. Under "Stock", set "SKU" and, for each location, the "Quantity".
6. Under "Organize", choose "Category", "Product type" and "Vendor".
7. Under "Visibility", choose "Active" (shoppers can find and buy it), "Draft" (only you can see it) or "Archived".
8. Under "Sales channels", choose where to sell it, then click "Save product".
note: Choose "Draft" if the product is not ready to sell.

## product-price-visibility
task: Change a product's price or hide it from the store
keywords: change price, edit price, update price, price, hide product, unpublish, draft, archive product, visibility, edit product
open: products
steps:
1. Open "Products" and click the product.
2. To change the price, edit "Selling price" under "Pricing".
3. To hide it, under "Visibility" choose "Draft" (only you can see it) or "Archived" (hidden and kept for your records). Choose "Active" to show it again.
4. Click "Save changes".

## create-discount
task: Create a discount or coupon code
keywords: discount, coupon, promo, promo code, discount code, offer, sale, percentage off, amount off, free shipping, buy x get y, voucher
open: discounts
steps:
1. Open "Discounts" and click "Create discount".
2. Choose the type: "Amount off products", "Buy X get Y", "Amount off order" or "Free shipping".
3. Under "Method" choose "Discount code" (shoppers type a code; "Generate random code" makes one) or "Automatic discount" (applied by itself; give it a "Title").
4. Under "Value" choose "Percentage (%)" or "Fixed amount ($)" and enter the amount.
5. Optional: "Minimum purchase requirements", "Maximum discount uses", and "Active dates" (set a "Start date").
6. Click "Save discount".
note: "Amount off products" and "Amount off order" have "Value". "Buy X get Y" has "Customer buys" and "Customer gets". "Free shipping" has "Countries" and "Shipping rates".

## menus
task: Create or edit a menu
keywords: menu, menus, create menu, footer menu, main menu, menu item, navigation menu, url redirect
open: menus
steps:
1. Open "Content", then "Menus".
2. Click "Create menu" (or open an existing menu to change it).
3. Fill in "Title", for example Main menu or Footer menu, and the "Handle".
4. Click "+ Add menu item", then fill in "Link name" and "Link".
5. Click "Save menu".
note: "URL redirects" on the same page sends an old address to a new one. The links shown in the theme's header are edited in the customizer (see the header menu links topic).

## add-page
task: Add a page such as About or Contact
keywords: page, add page, new page, about page, contact page, policy page, create page, store page
open: pages
steps:
1. Open "Pages" and click "Add page".
2. Fill in "Title" and "Content".
3. Choose "Visible" to publish it, or "Hidden" to keep it private.
4. Click "Save".
note: A visible page appears on your store at /pages/ followed by its handle.

## publish-theme
task: Publish a different theme
keywords: publish, publish theme, make live, switch theme, change theme, go live, live theme, new theme
open: online_store
steps:
1. Open the Online Store page.
2. Find the theme under "Draft themes" (the theme in use is shown at the top of the page).
3. Click "Publish" on it.
4. Confirm the question that appears. It says which theme it replaces.
note: The theme being replaced stays in your themes as a draft.

## store-settings
task: Change the store name, contact details, currency, units, time zone or order number format
keywords: store settings, store name, store email, contact email, phone number, store address, currency, time zone, timezone, units, metric, imperial, weight unit, order number, order id, prefix, suffix, general settings
open: settings
steps:
1. Open Settings. "General" is the first page.
2. Under "Business details", set "Store name", "Store email", "Phone number" and "Store address".
3. Under "Store defaults", choose "Unit system" ("Metric system" or "Imperial system"), "Default weight unit" (Kilogram, Gram, Pound or Ounce) and "Time zone".
4. Under "Order ID format", set "Prefix" and "Suffix" to change how order numbers look.
5. Save your changes.
note: "Store email" is the address used to contact your store. The store name is shown in your header when "Logo text" is empty.

## connect-stripe
task: Connect Stripe to accept card payments
keywords: stripe, payments, accept payments, card payments, credit card, payment gateway, publishable key, secret key, webhook secret, connect stripe, take payments, checkout payments
open: settings_payments
steps:
1. Open Settings and click "Payments".
2. In the "Stripe" section, enter your "Publishable key" and "Secret key" from your Stripe dashboard.
3. Optional: enter the "Webhook signing secret (optional)".
4. Click "Verify and connect". The button says "Verifying with Stripe…" while it checks the keys.
note: Payments go straight to your own Stripe account. If you see "Keys verified, but this Stripe account can't take payments yet", finish setting up the account in your Stripe dashboard. Never share your secret key in chat.

## bank-payout
task: Add the bank account where payouts are sent
keywords: bank account, payout, payouts, bank details, iban, bic, swift, ifsc, routing number, sort code, account number, receive money, withdraw
open: settings_payments
steps:
1. Open Settings and click "Payments".
2. In the "Bank account payout" section, choose your country or region. The fields change to match that country's banking rules.
3. Enter the "Account holder", bank name and account details, and re-enter the account number or IBAN to confirm it.
4. Choose the "Currency".
5. Click "Save bank details". If no account is added yet, click "Add bank account".
note: The full account number is stored securely and is never shown in full in the browser.

## shipping-charges
task: Set the shipping charge and free shipping
keywords: shipping charge, shipping cost, shipping price, flat rate, free shipping, free shipping threshold, delivery charge, shipping fee, minimum order for free shipping
open: settings_shipping
steps:
1. Open Settings and click "Shipping and delivery".
2. Under "Shipping charges", set "Flat rate". It is used when no rate in "Rates by country and weight" fits the order.
3. To offer free shipping, enter an amount in "Free shipping from". Free shipping applies once the order total, after discounts, reaches it. Leave it empty for no free shipping.
4. Click "Save".
note: Only people with permission to manage shipping can change these.

## shipping-rates
task: Add shipping rates by country and weight
keywords: shipping rates, shipping zones, rate by country, rate by weight, weight based shipping, international shipping, country shipping, delivery rates
open: settings_shipping
steps:
1. Open Settings and click "Shipping and delivery".
2. Under "Rates by country and weight", enter the "Country". Leave it blank to apply the rate anywhere.
3. Enter the weight range with "From" and "Under", and the "Price".
4. Click "Add rate".
note: Weights use your store's default weight unit (see "General" settings). A rate that fits the order is used instead of the flat rate.

## local-delivery-carriers
task: Set up local delivery or connect a courier
keywords: local delivery, own drivers, van, courier, carrier, third party carrier, tracking, tracking link, delivery partner, shipping partner
open: settings_shipping
steps:
1. Open Settings and click "Shipping and delivery".
2. For your own drivers or vans, go to "Local delivery", type a name such as "Our van" and click "Add local delivery". When you ship an order you name the driver.
3. For a courier, go to "Third-party carriers" and choose the carrier under "Connect a carrier".
4. Enter a name and the connection details, optionally a "Tracking link", then click "Save connection".
5. Use "Edit connection" or "Deactivate" later if you need to change or pause it.
note: Leave a field blank to keep what is already saved. Orders ship from your locations; use "Manage" under "Shipping origin" to see them.

## taxes
task: Set up taxes
keywords: tax, taxes, vat, gst, sales tax, tax rate, default tax rate, prices include tax, tax shipping, tax by country, tax by state
open: settings_taxes
steps:
1. Open Settings and click "Taxes and duties".
2. Under "Store defaults", set "Default tax rate (%)". It is used when no rate below matches the customer's address.
3. Tick "Prices include tax" if your prices already contain tax. Tax is then shown at checkout but not added to the total.
4. Tick "Charge tax on shipping" to tax shipping fees at the same rate. Click "Save".
5. For different rates by place, go to "Rates by destination", enter a name (for example VAT), the country, optionally the state or region, and the rate, then click "Add rate".
note: Only people with permission to manage tax can change these.

## checkout-settings
task: Change what customers fill in at checkout
keywords: checkout, checkout settings, guest checkout, require login, require sign in, full name, company name, address line 2, phone number at checkout, marketing opt-in, customer information
open: settings_checkout
steps:
1. Open Settings and click "Checkout".
2. To make customers sign in first, tick "Require customers to sign in to their account before checkout".
3. Under "Customer information", set "Full name", "Company name", "Address line 2" and "Shipping address phone number" to "Don't include", "Optional" or "Required" as offered.
4. Under "Marketing opt-in", choose whether the sign-up checkbox is hidden or shown, unchecked or preselected.
5. Save your changes.
note: Checkout language is managed under "Languages" in Settings.

## connect-domain
task: Connect a custom domain to your store
keywords: domain, custom domain, connect domain, dns, cname, a record, ssl, primary domain, make primary, godaddy, namecheap, cloudflare, remove domain, point domain
open: settings_domains
steps:
1. Open Settings and click "Domains".
2. Click "Connect existing".
3. Type your domain, for example shop.example.com, and choose whether it is for the "Online Store" or the "Customer Account".
4. Click "Connect", then add the DNS records shown (Type, Name / Host, Value / Points to) at your domain provider. Instructions are given for GoDaddy, VentraIP, Namecheap, Cloudflare and other providers.
5. Wait for DNS to update. The domain shows "Connected" once the records resolve; "Invalid DNS" means a record is wrong or missing.
6. To use it as the main address, use "Make primary" on that domain.
note: With Cloudflare set the proxy to DNS only (grey cloud) so the SSL certificate can be issued. Use "DNS setup" on a domain to see its records again and "Remove" to disconnect it. "Transfer domain" is not available yet; keep the domain at your registrar and use "Connect existing".

## add-collection
task: Create a collection of products
keywords: collection, collections, category, group products, smart collection, automated collection, manual collection, add collection, new collection, product group
open: collections
steps:
1. Open "Collections" and click "Add collection".
2. Enter the title and description.
3. Under "Collection type" choose "Manual" to pick products one by one, or "Automated" to add products by conditions.
4. For Manual, click "Add products" and tick the products. For Automated, add conditions (for example Vendor or Product type) and choose whether products must match "all conditions" or "any condition".
5. Optional: under "Search engine listing" set the "Page title", "Meta description" and "URL handle".
6. Click "Save".
note: "Include products from collections" lets a collection also show the products of other collections.

## add-customer
task: Add a customer
keywords: customer, add customer, new customer, create customer, customer details, customer address, customer tags, customer notes, tax exempt
open: add_customer
steps:
1. Open "Customers" and click "Add customer".
2. Under "Customer overview", enter "First name", "Last name", "Language" and a phone number. At least a name or an email is needed.
3. Tick "Customer agreed to receive marketing emails." only if they gave permission.
4. Optional: under "Default address" click "Add address" and fill it in.
5. Under "Tax details", choose "Collect tax", "Don't collect tax" or "Exempt".
6. Optional: add "Notes" (private) and "Tags", then click "Save".
note: Notes are private and are not shown to the customer.

## create-order
task: Create an order yourself
keywords: create order, new order, manual order, phone order, add order, order for customer, draft order, take an order
open: create_order
steps:
1. Open "Orders" and click "Create order".
2. Add the products and the customer, and fill in the order details on that page.
3. Save the order. It then appears in the "Orders" list.
note: To find an order later, use "Search and filter" at the top of the "Orders" list.

## fulfill-order
task: Mark an order as shipped (fulfil it)
keywords: fulfill order, fulfil order, fulfillment, ship order, mark as fulfilled, mark as shipped, shipped, delivery method, shipping label, unfulfilled, dispatch
open: orders
steps:
1. Open "Orders" and click the order.
2. In the unfulfilled items section, click "Mark as fulfilled".
3. In "Fulfill items", enter the "Delivery Method", for example Standard Shipping, Express or In-store Pickup.
4. Click "Confirm fulfillment". Inventory is updated automatically.
note: The order then shows "Fulfilled" and the items move to a fulfilment group. "Create shipping label" is also offered next to "Mark as fulfilled".

## collect-payment
task: Record a payment received for an order
keywords: collect payment, record payment, mark as paid, payment pending, cash on delivery, cod, bank transfer, paid, unpaid, partially paid, send invoice
open: orders
steps:
1. Open "Orders" and click the order. Its payment status shows as "Payment pending" or "Partially paid".
2. In the payment card, click "Collect payment".
3. Enter the amount, choose the method ("Manual / Cash on Delivery", "Credit Card", "Bank Transfer" or "Cash"), and optionally a "Reference / Transaction ID".
4. Save it to record the payment.
note: To ask the customer to pay, click "Send invoice" on a pending order instead.

## refund-order
task: Refund an order
keywords: refund, refund order, give money back, partial refund, refund amount, refund to gift card, refund reason, return money, damaged goods
open: orders
steps:
1. Open "Orders" and click the order.
2. Click "Refund".
3. Enter the "Refund Amount", choose a reason ("Order canceled", "Customer request", "Damaged goods", "Defective product" or "Other"), and which payment the money goes back to (for example the original payment method or a gift card).
4. Click "Refund amount".
note: The order then shows "Refunded" or "Partially refunded". A gift card that is deactivated or expired cannot receive a refund.

## cancel-order
task: Cancel an order
keywords: cancel order, cancel, cancelled, canceled, stop order, void order, release stock
open: orders
steps:
1. Open "Orders" and click the order.
2. Click "More actions", then "Cancel order".
3. Read the warning, then click "Cancel Order". Click "Keep Order" to go back.
note: Cancelling releases the committed inventory back to available stock and cannot be undone.

## adjust-stock
task: Change how many units of a product you have in stock
keywords: inventory, stock, adjust stock, update stock, stock quantity, quantity, available, on hand, add stock, received stock, correction, restock, set stock
open: inventory
steps:
1. Open "Inventory". Each product shows "Unavailable", "Committed", "Available", "On hand" and "Incoming".
2. Click the quantity you want to change in the "Available" or "On hand" column.
3. Choose "Set to" to type the new total, or "Add" to add or remove units.
4. Choose the "Reason for adjustment": "Correction", "Inventory count", "Received", "Damaged", "Returned" or "Promotion". Add a "Note (optional)" if you like.
5. Confirm the change. Use "View history" to see past changes.
note: "On hand" is Available + Committed + Unavailable. "Committed" is held for open orders and "Incoming" is on the way to your location.

## set-aside-stock
task: Set aside stock that cannot be sold
keywords: unavailable, set aside, damaged stock, quality control, safety stock, hold stock, put back, reserve stock
open: inventory
steps:
1. Open "Inventory" and click the "Unavailable" quantity of the product.
2. Enter the "Quantity to set aside" and choose the reason: "Damaged", "Quality control", "Safety stock" or "Other".
3. Click "Set aside". Use "Put back" later to make units available again.

## import-export-inventory
task: Import or export stock levels
keywords: import inventory, export inventory, csv, spreadsheet, bulk stock update, download stock, upload stock, stock levels file
open: inventory
steps:
1. Open "Inventory".
2. Click "Export" to download your current stock levels.
3. To update many products at once, click "Import" and choose your file in "Import inventory". Match each column of your file to a field, or choose "Don't import" for columns you do not need.

## stock-count
task: Count your physical stock
keywords: stock count, stock counts, cycle count, physical inventory, audit stock, reconcile, count sheet, stocktake, stock take
open: inventory
steps:
1. Open "Inventory" and click "Stock counts".
2. Download the "Physical inventory count sheet" to count in person. It lists every product variant with its current level.
3. Click "Start count session".
note: Use "Stock counts" to audit and reconcile physical inventory across locations.

## filter-inventory
task: Find products that are low or out of stock
keywords: low stock, out of stock, in stock, filter inventory, search inventory, committed, unavailable, find product stock
open: inventory
steps:
1. Open "Inventory".
2. Use the stock filter to choose "In stock", "Out of stock", "Low stock (≤ 5)", "Committed" or "Unavailable".
3. Use "Search and filter" to find a product by name.

## domain-troubleshoot-dns
task: Fix a domain stuck on "Invalid DNS" or see its records again
keywords: invalid dns, dns not working, domain not connecting, dns records, cname record, a record, ssl certificate, domain pending, fix domain, dns setup
open: settings_domains
steps:
1. Open Settings and click "Domains".
2. Find the domain showing "Invalid DNS" and click its "DNS setup" icon (shown next to domains that are not yet connected).
3. Under "Where is your domain registered?" choose GoDaddy, VentraIP, Namecheap, Cloudflare or "Other provider" to see matching instructions.
4. Add or fix the record shown in the Type / Name or Host / Value table at your provider, and remove any existing record with the same name (for example a "Parked" A record).
5. Wait for DNS to update. The status changes to "Connected" automatically once the records resolve; no need to come back and click anything.
note: With Cloudflare, set the proxy status to DNS only (grey cloud) so the SSL certificate can be issued. DNS changes usually apply within minutes but can take up to 48 hours.

## buy-or-transfer-domain
task: Buy a new domain or transfer one in
keywords: buy domain, buy new domain, transfer domain, register domain, purchase domain, new domain name, get a domain
open: settings_domains
steps:
1. Open Settings and click "Domains".
2. Click "Buy new domain" or "Transfer domain".
3. Read the message: neither is built in yet.
4. To buy one, get it from any registrar (GoDaddy, Namecheap, Cloudflare…), then click "Connect existing" to point it here.
5. To bring one in, keep it at your current registrar and click "Connect existing" to point it here.
note: Both buttons lead to the same "Connect existing" button, which opens the Connect existing domain form.

## connect-domain-for-customer-accounts
task: Use a separate domain for customer accounts
keywords: customer account domain, account domain, login domain, separate domain, accounts subdomain, online store domain vs account domain, sign in domain
open: settings_domains
steps:
1. Open Settings and click "Domains".
2. Click "Connect existing".
3. Type the domain, for example account.example.com, and set "Use for" to "Customer Account" instead of "Online Store".
4. Click "Connect", then add the DNS records shown at your domain provider, the same way as for a storefront domain.
note: The Domains list groups your domains under "Online Store" and "Customer Account" so you can see which does what.

## primary-domain-and-remove-domain
task: Make a domain the main address, or remove one
keywords: primary domain, make primary, main domain, default domain, remove domain, disconnect domain, delete domain, visit domain
open: settings_domains
steps:
1. Open Settings and click "Domains".
2. To make a connected domain the main address, click its "Make primary" icon. It then shows a "Primary" label.
3. To open a domain's live site in a new tab, click its "Visit" icon.
4. To disconnect a domain, click its "Remove" icon and confirm.
note: The primary domain has no "Remove" icon; make another domain primary first if you need to remove it.

## discount-customer-eligibility
task: Limit a discount to certain customers
keywords: customer eligibility, specific customers, customer segments, who can use discount, restrict discount, eligible customers, first time buyers, abandoned checkout, email subscribers
open: discounts
steps:
1. Open "Discounts", click "Create discount" (or open an existing one), and choose a type.
2. Under "Customer eligibility", choose "All customers", "Specific customer segments" or "Specific customers".
3. For segments, pick one: "Customers who have purchased", "Email subscribers", "Abandoned checkouts (last 30 days)" or "First-time buyers".
4. For specific customers, click "Browse customers" and tick who the discount applies to.
5. Click "Save discount".

## discount-usage-limits-and-minimums
task: Limit how many times a discount can be used, or require a minimum purchase
keywords: usage limit, maximum uses, limit uses, one per customer, minimum purchase, minimum order amount, minimum quantity, discount limit, limit discount uses
open: discounts
steps:
1. Open "Discounts" and open or create a discount.
2. Under "Minimum purchase requirements", choose "No minimum requirements", a minimum purchase amount, or "Minimum quantity of items", and enter the amount or quantity.
3. Under "Maximum discount uses", tick "Limit number of times this discount can be used in total" and enter a number.
4. Tick "Limit to one use per customer" to stop the same customer using it twice; their email or phone number is checked at checkout.
5. Click "Save discount".

## discount-combinations
task: Let a discount combine with other discounts
keywords: combine discounts, stack discounts, combinations, discount stacking, use discounts together, multiple discounts, can't combine
open: discounts
steps:
1. Open "Discounts" and open or create a discount.
2. Under "Combinations", tick which kinds this discount can be combined with: "Product discounts", "Order discounts" and, for discounts that are not Free shipping, "Shipping discounts".
3. Leave all three unticked so the discount cannot be combined with anything else.
4. Click "Save discount".
note: Eligible discounts are combined automatically when applied to an order.

## discount-active-dates
task: Schedule when a discount starts and ends
keywords: schedule discount, start date, end date, active dates, discount expiry, expire discount, future discount, start time, set end date
open: discounts
steps:
1. Open "Discounts" and open or create a discount.
2. Under "Active dates", set the "Start date" and "Start time".
3. Tick "Set end date" to give it an end date and time; leave it unticked to run with no end date.
4. Click "Save discount".
note: A discount with a start date in the future shows as "Scheduled" in the Discounts list, then "Active" once it begins, and "Expired" once its end date passes or it is deactivated.

## manage-existing-discounts
task: Activate, deactivate, tag or delete existing discounts
keywords: activate discount, deactivate discount, pause discount, delete discount, bulk discount actions, tag discount, export discounts, find discount, search discounts, discount status
open: discounts
steps:
1. Open "Discounts". Each discount's "Status" column shows "Active", "Scheduled" or "Expired".
2. Click a discount's status to open its menu, then click "Activate" or "Deactivate".
3. Tick the checkboxes next to several discounts, then use "Activate discounts", "Deactivate discounts", or the "•••" menu for "Add tags", "Remove tags" or "Delete discounts".
4. Use "Search and filter" at the top of the list, or the status buttons ("All", "Active", "Scheduled", "Expired"), to find a discount.
5. Click "Export" to download your discounts as a file.
note: Deleting a discount cannot be undone.

## add-or-switch-theme
task: Add a new theme or pick one from the theme library
keywords: new theme, add theme, theme library, discover themes, change theme, browse themes, preset theme, blank theme, theme limit, multiple themes
open: online_store
steps:
1. Open the Online Store page.
2. Under "Discover themes", use the category buttons to browse, then click "Add" on a theme you like. It is saved as a draft; your live theme isn't touched until you publish it.
3. To start from a blank theme instead, click "+ New" under "Draft themes" (or "Your themes" if you have none yet), name it, and click "Create".
4. Click "Edit theme" on the new draft to open it in the customizer.
note: You can have up to 20 themes; delete a draft to add another once you reach the limit. Picking your very first theme goes live right away.

## duplicate-rename-delete-theme
task: Duplicate, rename or delete a theme
keywords: duplicate theme, copy theme, rename theme, delete theme, remove theme, theme menu, theme options
open: online_store
steps:
1. Open the Online Store page.
2. Click the "⋯" menu on the theme (your live theme or a draft).
3. Click "Rename" to change its name, or "Duplicate" to save a copy as a new draft.
4. For a draft you no longer want, click "Delete" in the same menu and confirm.
note: "Edit code" in the same menu opens that theme's code editor. Your live theme has no "Delete" option; publish a different theme first if you want to remove it.
