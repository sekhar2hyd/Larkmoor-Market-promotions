$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$data = Join-Path $root "data"

$products = Import-Csv (Join-Path $data "products.csv")
$stores = Import-Csv (Join-Path $data "stores.csv")
$promotions = Import-Csv (Join-Path $data "promotions.csv")
$sales = Import-Csv (Join-Path $data "sales_weekly.csv")
$execution = Import-Csv (Join-Path $data "promo_execution.csv")
$claims = Import-Csv (Join-Path $data "vendor_claims.csv")

$productMap = @{}
foreach ($product in $products) { $productMap[$product.sku] = $product }
$storeMap = @{}
foreach ($store in $stores) { $storeMap[$store.store_id] = $store }

function Get-PromotionStores([string]$scope, [string]$storeId) {
  if ($scope -eq "All") { return $true }
  $store = $storeMap[$storeId]
  return $store -and $store.region -eq $scope
}

$salesByStoreSku = @{}
$salesByEvent = @{}
foreach ($row in $sales) {
  $baseKey = "$($row.store_id)|$($row.sku)"
  if (!$salesByStoreSku.ContainsKey($baseKey)) { $salesByStoreSku[$baseKey] = @() }
  $salesByStoreSku[$baseKey] += $row
  if ($row.event_id) {
    $eventKey = "$($row.event_id)|$($row.store_id)|$($row.sku)"
    if (!$salesByEvent.ContainsKey($eventKey)) { $salesByEvent[$eventKey] = @() }
    $salesByEvent[$eventKey] += $row
  }
}

$executionByEventStore = @{}
foreach ($row in $execution) {
  $executionByEventStore["$($row.event_id)|$($row.store_id)"] = $row
}

$fundingByEvent = @{}
foreach ($row in $claims) {
  if ($row.status -eq "Paid") {
    $key = $row.event_id
    $fundingByEvent[$key] = [double]$fundingByEvent[$key] + [double]$row.amount
  }
}

$recommendations = foreach ($promo in $promotions) {
  $start = [datetime]::Parse($promo.start_week_of)
  $weeks = [int]$promo.weeks
  $product = $productMap[$promo.sku]
  if (!$product) { continue }
  $baselineUnits = 0.0
  $actualUnits = 0.0
  $actualSales = 0.0
  $paidFunding = 0.0
  $executedStores = 0
  $eligibleStores = 0
  $sampleStores = 0

  foreach ($store in $stores) {
    if (!(Get-PromotionStores $promo.region_scope $store.store_id)) { continue }
    $eligibleStores++

    $executionKey = "$($promo.event_id)|$($store.store_id)"
    $executed = $executionByEventStore[$executionKey]
    if ($executed -and $executed.display_executed -eq "Yes") { $executedStores++ }

    $baseKey = "$($store.store_id)|$($promo.sku)"
    $baselineRows = @($salesByStoreSku[$baseKey] | Where-Object {
      $_.event_id -eq "" -and
      ([datetime]::Parse($_.week_start) -ge $start.AddDays(-56)) -and
      ([datetime]::Parse($_.week_start) -lt $start)
    } | Sort-Object week_start -Descending | Select-Object -First 8)

    $baselinePerWeek = if ($baselineRows.Count) {
      ($baselineRows | Measure-Object -Property units -Average).Average
    } else {
      $fallback = @($sales | Where-Object { $_.sku -eq $promo.sku -and $_.event_id -eq "" } | Sort-Object week_start -Descending | Select-Object -First 160)
      if ($fallback.Count) { ($fallback | Measure-Object -Property units -Average).Average } else { 0 }
    }
    $storeBaseline = [double]$baselinePerWeek * $weeks
    $baselineUnits += $storeBaseline
    if ($baselineRows.Count) { $sampleStores++ }

    $eventKey = "$($promo.event_id)|$($store.store_id)|$($promo.sku)"
    $actualRows = @($salesByEvent[$eventKey])
    foreach ($row in $actualRows) {
      $actualUnits += [double]$row.units
      $actualSales += [double]$row.net_sales
    }
  }

  $paidFunding = [double]$fundingByEvent[$promo.event_id]

  $unitCost = [double]$product.unit_cost
  $regularPrice = [double]$product.regular_price
  $baselineGM = $baselineUnits * ($regularPrice - $unitCost)
  $actualGM = $actualSales - ($actualUnits * $unitCost)
  $incrementalGM = ($actualGM + $paidFunding) - $baselineGM
  $incrementalUnits = $actualUnits - $baselineUnits
  $executionRate = if ($eligibleStores) { $executedStores / $eligibleStores } else { 0 }
  $baselineCoverage = if ($eligibleStores) { $sampleStores / $eligibleStores } else { 0 }
  $confidence = [Math]::Round(([Math]::Max(0.35, $executionRate) * 0.55 + [Math]::Max(0.25, $baselineCoverage) * 0.45) * 100)
  $decision = if ($incrementalGM -ge 0 -and $executionRate -ge 0.7) { "APPROVE" } elseif ($incrementalGM -gt 0) { "CHECK" } else { "REJECT" }
  $reason = if ($decision -eq "APPROVE") {
    "Incremental gross margin is positive and display execution exceeds 70%."
  } elseif ($decision -eq "CHECK") {
    "Profitability is positive, but display execution coverage is below 70%."
  } else {
    "Forecast incremental gross margin is negative after promotion discounts and baseline comparisons."
  }

  [pscustomobject]@{
    event_id = $promo.event_id
    sku = $promo.sku
    name = $product.description
    category = $product.category
    subcategory = $product.subcategory
    brand = $product.brand
    start_week = $promo.start_week_of
    weeks = $weeks
    mechanic = $promo.mechanic
    discount_pct = [int]$promo.discount_pct
    region_scope = $promo.region_scope
    display_required = [bool]::Parse($promo.display_required)
    regular_price = $regularPrice
    unit_cost = $unitCost
    baseline_units = [Math]::Round($baselineUnits, 1)
    actual_units = [Math]::Round($actualUnits, 1)
    incremental_units = [Math]::Round($incrementalUnits, 1)
    baseline_gm = [Math]::Round($baselineGM, 2)
    actual_gm = [Math]::Round($actualGM, 2)
    paid_vendor_funding = [Math]::Round($paidFunding, 2)
    incremental_gm = [Math]::Round($incrementalGM, 2)
    execution_rate = [Math]::Round($executionRate * 100, 1)
    baseline_coverage = [Math]::Round($baselineCoverage * 100, 1)
    confidence = [Math]::Min(99, [int]$confidence)
    decision = $decision
    reason = $reason
  }
}

$out = Join-Path $root "data\recommendations.json"
$recommendations | ConvertTo-Json -Depth 4 | Set-Content -Encoding UTF8 $out
Write-Host "Wrote $($recommendations.Count) recommendations to $out"
